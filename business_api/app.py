"""FastAPI app factory for CostFlow cloud business writes."""

from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from costflow.services.cloud_runtime import canonical_content_hash, canonical_snapshot_content_hash
from costflow.services.runtime_presentation import (
    DISPLAY_DERIVATION_VERSION,
    LEGACY_PRESENTATION_CONTRACT_VERSION,
    PRESENTATION_CONTRACT_VERSION,
    SUPPORTED_PRESENTATION_CONTRACT_VERSIONS,
)

from .account_security import (
    AccountSecurityStore,
    InMemoryAccountSecurityStore,
    PostgresAccountSecurityStore,
)
from .ai_analysis_jobs import APPLY_AI_COST_ANALYSIS_JOB_TYPE
from .analysis_projections import ANALYSIS_VIEW_KEYS
from .auth import AuthBackend, AuthBackendUnavailable, AuthError, SupabaseAuthBackend
from .change_events import (
    ORG_SCOPE_KEY,
    ChangeEventStore,
    InMemoryChangeEventStore,
    PostgresChangeEventStore,
    normalize_scope_key,
    sse_event_stream,
)
from .config import Settings
from .file_imports import ORG_ID, SOURCE_IMPORT_TYPES, apply_business_file_import
from .impact import ImpactGraph
from .import_lifecycle import PostgresImportLifecycleStore
from .lark_login import LARK_TOKEN_PREFIX, LarkLoginService, create_lark_router
from .lark_login_store import PostgresLarkStore
from .lark_provider import PENDING_ROLE, LarkProvider, LarkSettings
from .models import (
    ApiError,
    ClientDiagnosticListResponse,
    ClientDiagnosticRequest,
    ClientDiagnosticResponse,
    CompactMutationReceiptRequest,
    ComputeJobListResponse,
    ComputeJobResponse,
    ComputeJobRunResponse,
    ComputeJobStartRequest,
    EditHistoryMoveRequest,
    HealthInfo,
    ImpactManifest,
    LoginRequest,
    MutationBatchRequest,
    MutationCommitResponse,
    MutationDryRunRequest,
    MutationDryRunResponse,
    MutationReceiptRequest,
    PasswordChangeRequest,
    ProjectMappingsBatchRequest,
    QueueStatus,
    ReadModelEnvelope,
    RecoverableMutationListResponse,
    ReportSnapshotCreateRequest,
    ReportSnapshotListResponse,
    ReportSnapshotResponse,
    RuntimeProjectionManifest,
    RuntimeSnapshotEnvelope,
    RuntimeSnapshotManifest,
    SourceDeltaCommitRequest,
    SourceDeltaCompressedRequest,
    SourceDeltaPreviewResponse,
    SourceDeltaResultRequest,
    SourceImportRequest,
    SourceImportResponse,
    SourceInventoryRequest,
    SourceInventoryResponse,
    SourceRevisionResponse,
    TokenResponse,
    UserContext,
    VersionInfo,
)
from .permissions import (
    ACTION_EDIT_BUSINESS,
    ACTION_GENERATE_REPORTS,
    ACTION_IMPORT_SOURCE_DATA,
    RULE_OVERRIDABLE_ACTIONS,
    check_business_permission,
    mutation_action,
)
from .postgres_pool import AsyncPostgresPool
from .postgres_read_models import PostgresReadModelProvider
from .read_models import (
    InvalidReadModelCursor,
    ReadModelPending,
    ReadModelProvider,
    ReadModelUnavailable,
    UnavailableReadModelProvider,
    build_read_model_envelope,
)
from .repository import (
    BusinessRepository,
    ComputeJobNotFound,
    InMemoryBusinessRepository,
    MutationRejected,
    ReportSnapshotNotFound,
    RevisionConflict,
    UnknownImpact,
    _job_project_ids,
)
from .runtime_query_transfers import RuntimeTransferPending
from .runtime_snapshot_builder import (
    _candidate_rows_payload as _candidate_rows_payload,
)
from .runtime_snapshot_builder import (
    _compact_runtime_payload as _compact_runtime_payload,
)
from .runtime_snapshot_builder import (
    _runtime_complete_snapshot_payload as _runtime_complete_snapshot_payload,
)
from .runtime_snapshot_builder import (
    _runtime_cost_code_candidate_source as _runtime_cost_code_candidate_source,
)
from .runtime_snapshot_builder import (
    _runtime_dropdown_candidate_source as _runtime_dropdown_candidate_source,
)
from .runtime_snapshot_builder import (
    _runtime_dropdown_candidate_sources as _runtime_dropdown_candidate_sources,
)
from .runtime_snapshot_builder import (
    _runtime_event_scope_keys as _runtime_event_scope_keys,
)
from .runtime_snapshot_builder import (
    _runtime_org_project_budget_payload as _runtime_org_project_budget_payload,
)
from .runtime_snapshot_builder import (
    _runtime_project_ids as _runtime_project_ids,
)
from .runtime_snapshot_builder import (
    _runtime_requested_project_ids as _runtime_requested_project_ids,
)
from .runtime_snapshot_builder import (
    _runtime_scope_project_rows as _runtime_scope_project_rows,
)
from .runtime_snapshot_builder import (
    _runtime_snapshot_payload as _runtime_snapshot_payload,
)
from .runtime_snapshot_builder import (
    _scope_project_payload as _scope_project_payload,
)
from .runtime_snapshot_cache import RuntimeSnapshotCache
from .runtime_snapshots import (
    canonical_view_key,
    normalize_runtime_preferences,
)
from .secure_file_import_router import create_secure_file_import_router
from .secure_file_imports import (
    ImportAuthorizationError,
    ImportConflictError,
    ImportRequest,
    SecureImportService,
)
from .security import LoginLockoutStore
from .sessions import NoopSessionChecker, PostgresSessionChecker, SessionChecker, SessionCheckError
from .source_data_read import PostgresSourceDataProvider, create_source_data_router

VERSION_EXEMPT_PATHS = {"/health", "/ready", "/meta/version", "/docs", "/redoc", "/openapi.json", "/auth/lark/callback"}
FORCED_PASSWORD_CHANGE_PATHS = {"/auth/logout", "/auth/password"}
VERSION_RE = re.compile(r"\d+")


def _request_id(header_value: str | None) -> str:
    value = (header_value or "").strip()
    return value or uuid.uuid4().hex


def _version_tuple(version: str) -> tuple[int, ...]:
    values = [int(match.group(0)) for match in VERSION_RE.finditer(version or "")]
    return tuple(values[:3] or [0])


def _is_version_older(client_version: str, minimum: str) -> bool:
    left = _version_tuple(client_version)
    right = _version_tuple(minimum)
    width = max(len(left), len(right))
    return left + (0,) * (width - len(left)) < right + (0,) * (width - len(right))


def _etag_matches(if_none_match: str, etag: str) -> bool:
    expected = str(etag or "").strip()
    for token in str(if_none_match or "").split(","):
        candidate = token.strip()
        if candidate == "*":
            return True
        if candidate.removeprefix("W/") == expected.removeprefix("W/"):
            return True
    return False


def _a8_read_model_response(
    *,
    response: Response,
    read_model: str,
    scope: dict[str, Any],
    payload: dict[str, Any],
    if_none_match: str,
) -> ReadModelEnvelope | Response:
    etag = f'"{str(payload.get("canonical_hash") or "")}"'
    headers = {
        "ETag": etag,
        "X-Projection-Revision": str(payload.get("projection_revision") or ""),
    }
    if _etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=headers)
    for key, value in headers.items():
        response.headers[key] = value
    envelope = build_read_model_envelope(
        read_model,
        scope=scope,
        payload=payload,
        generated_at=str(payload.get("generated_at") or ""),
    )
    projection_revision = str(payload.get("projection_revision") or "").strip()
    if projection_revision:
        envelope.snapshot_version = projection_revision
    return envelope


def _ids(request: Request) -> tuple[str, str]:
    operation_id = getattr(request.state, "operation_id", "")
    diagnostics_id = getattr(request.state, "diagnostics_id", "")
    return operation_id, diagnostics_id


def _client_ip(request: Request, settings: Settings) -> str:
    client = request.client
    client_host = str(client.host) if client is not None else ""
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",", 1)[0].strip()
    if forwarded and client_host in set(settings.trusted_proxy_ips):
        return forwarded
    return client_host


def _require_project_access(project_ids: list[str], user: UserContext) -> None:
    requested = [
        str(project_id or "").strip() for project_id in project_ids if str(project_id or "").strip()
    ]
    if not requested:
        return
    if str(user.role or "").strip() in {"super_admin", "admin"}:
        return
    allowed = {str(project_id or "").strip() for project_id in user.project_ids}
    denied = [project_id for project_id in requested if project_id not in allowed]
    if denied:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "project_access_denied",
                "message": f"missing project access for {', '.join(denied)}",
            },
        )


def _read_model_project_scope(project_ids: list[str], user: UserContext) -> tuple[str, ...]:
    del user
    requested = tuple(
        sorted({str(value or "").strip() for value in project_ids if str(value or "").strip()})
    )
    return requested


def _require_admin_access(user: UserContext, *, feature: str) -> None:
    role = str(user.role or "").strip()
    if role in {"super_admin", "admin"}:
        return
    raise HTTPException(
        status_code=403,
        detail={
            "code": "admin_access_required",
            "message": f"{feature} currently requires admin access",
        },
    )


async def _require_business_permission(
    repository: BusinessRepository,
    user: UserContext,
    *,
    action: str,
    project_ids: list[str],
) -> None:
    decision = await check_business_permission(
        repository,
        user,
        action=action,
        project_ids=project_ids,
    )
    if decision.allowed:
        return
    raise HTTPException(
        status_code=403,
        detail={
            "code": "business_permission_denied",
            "message": decision.reason,
        },
    )


def _apply_mutation_write_contract(
    body: MutationDryRunRequest,
    *,
    idempotency_key: str,
    actor_session_id: str,
) -> None:
    body_actor_session_id = str(body.actor_session_id or "").strip()
    header_actor_session_id = str(actor_session_id or "").strip()
    clean_actor_session_id = body_actor_session_id or header_actor_session_id
    if not clean_actor_session_id:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "actor_session_id_required",
                "message": "actor_session_id is required for business mutations",
            },
        )
    body_idempotency_key = str(body.idempotency_key or body.client_mutation_id or "").strip()
    header_idempotency_key = str(idempotency_key or "").strip()
    clean_idempotency_key = header_idempotency_key or body_idempotency_key
    if not clean_idempotency_key:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "idempotency_key_required",
                "message": "Idempotency-Key is required for business mutations",
            },
        )
    if (
        header_idempotency_key
        and body_idempotency_key
        and header_idempotency_key != body_idempotency_key
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "idempotency_key_mismatch",
                "message": "Idempotency-Key must match client_mutation_id",
            },
        )
    body.actor_session_id = clean_actor_session_id
    body.idempotency_key = clean_idempotency_key


def _apply_source_import_write_contract(
    body: SourceImportRequest,
    *,
    idempotency_key: str,
    actor_session_id: str,
) -> None:
    body_actor_session_id = str(body.actor_session_id or "").strip()
    header_actor_session_id = str(actor_session_id or "").strip()
    clean_actor_session_id = body_actor_session_id or header_actor_session_id
    if not clean_actor_session_id:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "actor_session_id_required",
                "message": "actor_session_id is required for source imports",
            },
        )
    body_idempotency_key = str(body.idempotency_key or body.client_import_id or "").strip()
    header_idempotency_key = str(idempotency_key or "").strip()
    clean_idempotency_key = header_idempotency_key or body_idempotency_key
    if not clean_idempotency_key:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "idempotency_key_required",
                "message": "Idempotency-Key is required for source imports",
            },
        )
    if (
        header_idempotency_key
        and body_idempotency_key
        and header_idempotency_key != body_idempotency_key
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "idempotency_key_mismatch",
                "message": "Idempotency-Key must match client_import_id",
            },
        )
    body.actor_session_id = clean_actor_session_id
    body.idempotency_key = clean_idempotency_key


def _apply_report_snapshot_write_contract(
    body: ReportSnapshotCreateRequest,
    *,
    idempotency_key: str,
    actor_session_id: str,
) -> None:
    body_actor_session_id = str(body.actor_session_id or "").strip()
    header_actor_session_id = str(actor_session_id or "").strip()
    clean_actor_session_id = body_actor_session_id or header_actor_session_id
    if not clean_actor_session_id:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "actor_session_id_required",
                "message": "actor_session_id is required for report snapshots",
            },
        )
    body_idempotency_key = str(body.idempotency_key or body.client_snapshot_id or "").strip()
    header_idempotency_key = str(idempotency_key or "").strip()
    clean_idempotency_key = header_idempotency_key or body_idempotency_key
    if not clean_idempotency_key:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "idempotency_key_required",
                "message": "Idempotency-Key is required for report snapshots",
            },
        )
    if (
        header_idempotency_key
        and body_idempotency_key
        and header_idempotency_key != body_idempotency_key
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "code": "idempotency_key_mismatch",
                "message": "Idempotency-Key must match client_snapshot_id",
            },
        )
    body.actor_session_id = clean_actor_session_id
    body.idempotency_key = clean_idempotency_key


def _permission_for_import_type(import_type: str) -> str:
    action_by_type = {
        "contract_ledger": "import_contract_ledger",
        "cost_code_dict": "import_cost_code_dict",
        "off_process_cost": "import_off_process_cost",
        "project_area": "import_project_area",
        "project_budget": "import_budget",
        "project_master": "import_project_master",
        "vendor_master": "import_vendor_master",
    }
    return action_by_type.get(str(import_type or "").strip(), ACTION_IMPORT_SOURCE_DATA)


async def _record_auth_diagnostic(
    request: Request,
    *,
    username: str,
    outcome: str,
    severity: str,
    message: str,
    retry_after_seconds: int = 0,
) -> None:
    repository: BusinessRepository = request.app.state.repository
    operation_id, diagnostics_id = _ids(request)
    try:
        await repository.record_client_diagnostic(
            ClientDiagnosticRequest(
                severity=severity,
                component="auth.login",
                message=message,
                context={
                    "event_type": "login",
                    "outcome": outcome,
                    "username": str(username or "").strip(),
                    "ip_address": _client_ip(request, request.app.state.settings),
                    "client_version": request.headers.get("x-costflow-client-version", ""),
                    "retry_after_seconds": retry_after_seconds,
                },
                redacted=True,
            ),
            user=UserContext(
                user_id=f"auth:{str(username or '').strip() or 'unknown'}",
                role="system",
                display_name="auth",
            ),
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )
    except Exception:
        pass


def _error_payload(
    request: Request,
    *,
    code: str,
    message: str,
    retryable: bool = False,
) -> dict[str, Any]:
    operation_id, diagnostics_id = _ids(request)
    return ApiError(
        code=code,
        message=message,
        operation_id=operation_id,
        diagnostics_id=diagnostics_id,
        retryable=retryable,
    ).model_dump()


def _json_error(
    request: Request,
    status_code: int,
    *,
    code: str,
    message: str,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    payload = _error_payload(request, code=code, message=message, retryable=retryable)
    payload.update(extra or {})
    response = JSONResponse(
        status_code=status_code,
        content=payload,
    )
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


def _default_repository(
    settings: Settings, *, connection_pool: AsyncPostgresPool | None = None
) -> BusinessRepository:
    if settings.business_db_dsn:
        from .postgres_repository import PostgresBusinessRepository

        return PostgresBusinessRepository(
            settings.business_db_dsn,
            connection_pool=connection_pool,
        )
    if settings.business_read_db_path:
        from .sqlite_repository import SQLiteBusinessRepository

        return SQLiteBusinessRepository(settings.business_read_db_path)
    return InMemoryBusinessRepository()


def _validate_production_settings(settings: Settings) -> None:
    if not settings.is_production:
        return
    if not settings.business_db_dsn:
        raise RuntimeError("production requires BUSINESS_DB_DSN")
    if settings.business_read_db_path:
        raise RuntimeError("production cannot configure BUSINESS_READ_DB_PATH")
    if not settings.active_session_enforcement_enabled:
        raise RuntimeError("production requires active session enforcement")


def _validate_production_components(app: FastAPI) -> None:
    if not app.state.settings.is_production:
        return
    from .postgres_read_models import PostgresReadModelProvider
    from .postgres_repository import PostgresBusinessRepository

    if not isinstance(app.state.repository, PostgresBusinessRepository):
        raise RuntimeError("production requires PostgresBusinessRepository")
    if not isinstance(app.state.read_model_provider, PostgresReadModelProvider):
        raise RuntimeError("production requires PostgresReadModelProvider")
    if not isinstance(app.state.session_checker, PostgresSessionChecker):
        raise RuntimeError("production requires PostgresSessionChecker")
    if not isinstance(app.state.account_security, PostgresAccountSecurityStore):
        raise RuntimeError("production requires PostgresAccountSecurityStore")
    if not isinstance(app.state.import_lifecycle_store, PostgresImportLifecycleStore):
        raise RuntimeError("production requires PostgresImportLifecycleStore")
    if not isinstance(app.state.change_event_store, PostgresChangeEventStore):
        raise RuntimeError("production requires PostgresChangeEventStore")
    shared_pool = app.state.async_postgres_pool
    if shared_pool is None:
        raise RuntimeError("production requires the bounded async PostgreSQL pool")
    for name in (
        "repository",
        "session_checker",
        "account_security",
        "change_event_store",
        "import_lifecycle_store",
    ):
        if getattr(getattr(app.state, name), "_pool", None) is not shared_pool:
            raise RuntimeError(f"production {name} must use the shared async PostgreSQL pool")


def _default_account_security(
    settings: Settings, *, connection_pool: AsyncPostgresPool | None = None
) -> AccountSecurityStore:
    if settings.business_db_dsn:
        return PostgresAccountSecurityStore(
            dsn=settings.business_db_dsn,
            failure_limit=settings.login_failure_limit,
            lockout_seconds=settings.login_lockout_seconds,
            escalation_seconds=settings.login_lockout_escalation_seconds,
            escalation_after_locks=settings.login_lockout_escalation_after_locks,
            window_seconds=settings.login_failure_window_seconds,
            connection_pool=connection_pool,
        )
    return InMemoryAccountSecurityStore(
        LoginLockoutStore(
            failure_limit=settings.login_failure_limit,
            lockout_seconds=settings.login_lockout_seconds,
            escalation_seconds=settings.login_lockout_escalation_seconds,
            escalation_after_locks=settings.login_lockout_escalation_after_locks,
            window_seconds=settings.login_failure_window_seconds,
        )
    )


async def _require_postgres_ready(connection_pool: AsyncPostgresPool) -> None:
    """Verify the running production API is using the restricted, migrated database path."""
    async with connection_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                select
                    current_user = 'costflow_business' as restricted_role,
                    exists(
                        select 1 from information_schema.columns
                        where table_schema = current_schema()
                          and table_name = 'business_mutations'
                          and column_name = 'authoritative_result'
                    ) as authoritative_result_ready,
                    to_regclass('business_revisions') is not null as revisions_ready,
                    to_regclass('cloud_sessions') is not null as sessions_ready,
                    to_regclass('business_login_lockouts') is not null as lockouts_ready,
                    to_regclass('business_user_security') is not null as user_security_ready,
                    to_regclass('business_auth_audit') is not null as auth_audit_ready,
                    to_regclass('business_change_events') is not null
                      and to_regclass('business_event_delivery_counter') is not null
                      and to_regclass('business_mutation_event_receipts') is not null
                      and exists(select 1 from pg_catalog.pg_attribute
                        where attrelid=to_regclass('business_change_events')
                          and attname='delivery_sequence' and not attisdropped) as events_ready,
                    to_regclass('business_source_snapshot_manifests') is not null as manifests_ready,
                    to_regclass('business_source_metadata') is not null as source_metadata_ready,
                    to_regclass('cloud_knowledge_base_entries') is not null as knowledge_ready,
                    to_regclass('cloud_reconciliation_results') is not null as reconciliation_ready,
                    to_regclass('cloud_source_version_records') is not null as source_versions_ready,
                    to_regclass('cloud_source_import_versions') is not null
                      as source_import_versions_ready,
                    to_regclass('business_cutover_runs') is not null as cutover_runs_ready,
                    to_regclass('business_cutover_before_images') is not null
                      as cutover_before_images_ready,
                    exists(
                        select 1 from pg_catalog.pg_attribute
                        where attrelid=to_regclass('business_cutover_before_images')
                          and attname='applied_content_hash' and not attisdropped
                    ) as cutover_applied_hash_ready,
                    to_regclass('business_report_capture_outputs') is not null
                      as report_capture_outputs_ready,
                    to_regclass('cloud_cost_snapshots') is not null
                      as cost_snapshots_ready,
                    to_regprocedure('prune_business_change_events(timestamptz)') is not null
                      as event_prune_ready,
                    exists(
                        select 1 from information_schema.columns
                        where table_schema = current_schema()
                          and table_name = 'cloud_sessions'
                          and column_name = 'login_at'
                    ) as absolute_session_age_ready,
                    exists(
                        select 1 from information_schema.columns
                        where table_schema = current_schema()
                          and table_name = 'business_compute_jobs'
                          and column_name = 'request_scope'
                    ) as job_scope_ready,
                    exists(
                        select 1 from information_schema.columns
                        where table_schema = current_schema()
                          and table_name = 'source_transactions'
                          and column_name = 'is_deleted'
                    ) as source_tombstones_ready,
                    not exists (
                        select 1
                        from unnest(array[
                            'cell_state',
                            'cloud_budget_import_batches',
                            'cloud_budget_rows',
                            'cloud_contract_ledger',
                            'cloud_contract_ledger_lines',
                            'cloud_contract_row_overrides',
                            'cloud_cost_code_dict',
                            'cloud_cost_code_overrides',
                            'cloud_custom_cell_values',
                            'cloud_custom_columns',
                            'cloud_filter_synonyms',
                            'cloud_off_process_cost',
                            'cloud_project_budget_tabs',
                            'cloud_project_budget_versions',
                            'cloud_project_cost_overrides',
                            'cloud_project_mapping',
                            'cloud_project_master',
                            'cloud_project_profile',
                            'cloud_report_revision_versions',
                            'cloud_report_snapshots',
                            'cloud_report_versions',
                            'cloud_vendor_mapping',
                            'cloud_vendor_master',
                            'split_rows'
                        ]) as required_baseline(table_name)
                        where to_regclass('public.' || required_baseline.table_name) is null
                    ) as external_business_baseline_ready,
                    exists(
                        select 1 from information_schema.columns
                        where table_schema = current_schema()
                          and table_name = 'ai_cost_analysis'
                          and column_name = 'content_hash'
                    ) as ai_content_hash_ready,
                    not has_table_privilege('anon', 'business_mutations', 'select') as anon_denied,
                    not has_table_privilege('authenticated', 'business_mutations', 'select') as authenticated_denied
                """
            )
            row = await cur.fetchone()
            if not row or not all(bool(row[key]) for key in row):
                raise RuntimeError("production database role or required migrations are not ready")
            # This candidate includes the ordinary contract paths. Readiness
            # must therefore prove their fixed schema on the actual runtime
            # connection, not merely the older image-only baseline.
            from pathlib import Path

            from .source_contract_schema import require_schema_ready

            await require_schema_ready(cur, root=Path(__file__).resolve().parents[1])


def _default_read_model_provider(settings: Settings) -> ReadModelProvider:
    if settings.business_db_dsn:
        from .postgres_read_models import PostgresReadModelProvider

        return PostgresReadModelProvider(
            settings.business_db_dsn,
            pool_min_size=settings.postgres_read_pool_min_size,
            pool_max_size=settings.postgres_read_pool_max_size,
            pool_timeout_seconds=settings.postgres_read_pool_timeout_seconds,
        )
    if settings.business_read_db_path:
        from .sqlite_read_models import SQLiteReadModelProvider

        return SQLiteReadModelProvider(settings.business_read_db_path)
    return UnavailableReadModelProvider("BUSINESS_READ_DB_PATH is not configured")


def _default_session_checker(
    settings: Settings, *, connection_pool: AsyncPostgresPool | None = None
) -> SessionChecker:
    if settings.business_db_dsn:
        return PostgresSessionChecker(
            settings.business_db_dsn,
            enabled=settings.active_session_enforcement_enabled,
            connection_pool=connection_pool,
        )
    return NoopSessionChecker()


def _require_runtime_scope_access(scope_key: str, user: UserContext) -> str:
    del user
    clean_scope = str(scope_key or "").strip()
    if not clean_scope:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "invalid_runtime_scope",
                "message": "scope_key must be __org__ or a project UID",
            },
        )
    return normalize_scope_key(clean_scope)


async def _runtime_materialized_snapshot(
    cache: RuntimeSnapshotCache,
    provider: ReadModelProvider,
    *,
    view_key: str,
    scope_key: str,
    user: UserContext,
    event_sequence: int,
    event_scope_keys: tuple[str, ...] = (),
    cursor: str = "",
    limit: int = 1000,
    source_keys: tuple[str, ...] = (),
    project_ids: tuple[str, ...] = (),
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
    include_preferences: bool = True,
    complete_flow: bool = False,
    flow_bundle: bool = False,
    flow_root: bool = False,
    flow_bucket_rows: bool = False,
    flow_row_hash_schema: str = "",
    flow_row_encoding: str = "normalized-row-arrays.v3",
    flow_chunk_sink: Any = None,
    flow_parts_identity: tuple = (),
    flow_parts_blocks: bool = False,
    flow_parts_deadline: float | None = None,
    flow_content_repository: Any = None,
    project_facts_schema: str = "project_facts.v2",
) -> tuple[dict[str, Any], str, str, str]:
    """Reuse one exact-hash snapshot while its durable event cursor is unchanged."""

    clean_view = canonical_view_key(view_key)
    if flow_root and not (flow_bundle and complete_flow and clean_view == "flow" and not cursor):
        raise ValueError("FLOW content roots require a complete bundle")
    if flow_row_hash_schema not in {"", "flow_row_buckets.v1", "flow_template_row_buckets.v1"} or (flow_row_hash_schema and not flow_bucket_rows):
        raise ValueError("unsupported FLOW row checksum negotiation")
    row_checksum = (flow_row_hash_schema or "flow_row_buckets.v1") if flow_bucket_rows else ""
    if flow_bucket_rows and not flow_root:
        raise ValueError("bucket row checksums require FLOW root authority")
    if project_facts_schema not in {"project_facts.v1", "project_facts.v2", "project_facts.v3"}:
        raise ValueError("unsupported project facts contract")
    if complete_flow and (clean_view != "flow" or cursor):
        raise ValueError("complete FLOW transfer requires the first FLOW scope")
    preference_reader = getattr(provider, "user_column_preferences", None)
    project_preferences = {}
    if clean_view == "project_facts" and callable(preference_reader):
        from .project_analysis_outputs import PROJECT_ANALYSIS_VIEWS

        for view in sorted(PROJECT_ANALYSIS_VIEWS):
            value = await run_in_threadpool(lambda view=view: preference_reader(user_id=user.user_id, view_key=view))
            project_preferences[view] = normalize_runtime_preferences(view, value)
    if include_preferences and callable(preference_reader) and clean_view != "project_facts":
        preferences = await run_in_threadpool(
            lambda: preference_reader(user_id=user.user_id, view_key=clean_view)
        )
    else:
        preferences = {}
    permission_identity = (
        (user.user_id, user.role, tuple(user.project_ids))
        if clean_view in {"permissions", "permission_self"}
        else (user.role, tuple(sorted(user.project_ids)))
    )
    published_reader = getattr(provider, "project_runtime_snapshot", None)
    if (callable(published_reader) and clean_view in {"project_facts", "cost_code", "supplier", "fee_category", "payment", "cost_summary_detail"}
            and scope_key != ORG_SCOPE_KEY and presentation_contract_version == PRESENTATION_CONTRACT_VERSION):
        if cursor or project_ids not in ((), (scope_key,)):
            raise ValueError("runtime project scope or cursor is invalid")
        # Always check the active project and pending generation, even when the
        # immutable payload is already in RAM. The query reads only small metadata.
        published = await run_in_threadpool(lambda: published_reader(project_id=scope_key, view_key="project_facts"))
        if (clean_view == "project_facts" and not include_preferences
                and project_facts_schema == published[0].get("schema_version", "project_facts.v2")):
            return {**published[0], "preferences": project_preferences}, *published[1:]
        # Active users read the same non-hidden project facts. Edit scope is
        # enforced at mutation time; personal preferences stay outside this key.
        key = ("published-project", user.org_id, clean_view, scope_key,
               presentation_contract_version, DISPLAY_DERIVATION_VERSION, project_facts_schema, published[1], published[2])

        async def load_published():
            if clean_view == "project_facts":
                if project_facts_schema == "project_facts.v1" or (
                    project_facts_schema == "project_facts.v2" and published[0].get("schema_version") == "project_facts.v3"
                ):
                    from costflow.services.project_facts import (
                        legacy_project_facts,
                        project_facts_v2,
                    )

                    from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, encode_project_facts

                    def legacy():
                        facts, _, revision, generated = published_reader(
                            project_id=scope_key, view_key="project_facts", metadata_only=False,
                            expected_hash=published[1])
                        compatible = legacy_project_facts(facts) if project_facts_schema == "project_facts.v1" else project_facts_v2(facts)
                        encoded, digest = encode_project_facts(compatible)
                        return {**published[0], "schema_version": project_facts_schema, PAYLOAD_GZIP_KEY: encoded}, digest, revision, generated

                    return await run_in_threadpool(legacy)
                return await run_in_threadpool(lambda: published_reader(
                    project_id=scope_key, view_key="project_facts", metadata_only=False, expected_hash=published[1], encoded=True))
            # Released clients still receive their old wire contract. They use
            # the identical display assembler with bounded cache construction;
            # no presentation rows or time-period matrices are persisted.
            from costflow.services.project_fact_snapshot import materialize_project_view

            from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, encode_published_payload

            def materialize():
                facts, digest, revision, generated = published_reader(
                    project_id=scope_key, view_key="project_facts", metadata_only=False, expected_hash=published[1])
                view = materialize_project_view(facts, clean_view, expected_hash=digest,
                                                expected_org_id=user.org_id, expected_project_id=scope_key)
                view.pop("source_authority", None)
                digest = canonical_snapshot_content_hash(view)
                metadata = RuntimeSnapshotCache._manifest((view, digest, revision, generated))[0]
                return {**metadata, PAYLOAD_GZIP_KEY: encode_published_payload(view)}, digest, revision, generated

            return await run_in_threadpool(materialize)

        if not include_preferences:
            payload, digest, revision, generated = await cache.get_manifest_or_load(key, load_published)
            if clean_view == "project_facts":
                payload = {**payload, "preferences": project_preferences}
            return payload, digest, revision, generated
        payload, digest, revision, generated = await cache.get_or_load(key, load_published)
        if clean_view == "project_facts":
            return {**payload, "preferences": project_preferences}, digest, revision, generated
        return ({**payload, "preferences": normalize_runtime_preferences(clean_view, preferences)},
                digest, revision, generated)
    # Reading a bounded FLOW page or a small master/summary never joins the
    # mutation worker queue. Check the published scope before reusing a cache.
    project_barrier = getattr(provider, "require_runtime_project_inputs", None)
    query = {"view_key": clean_view, "scope_key": scope_key, "project_ids": project_ids}
    guarded_view = clean_view in {"flow", "cost_summary", "metrics", "cost_code", "supplier", "fee_category", "payment"}
    generation = ()
    if guarded_view and callable(project_barrier):
        try:
            generation = await run_in_threadpool(lambda: project_barrier(query))
        except ReadModelUnavailable:
            if not (flow_bundle and clean_view == "flow"):
                raise
            # Source completeness remains independently validated. Financial
            # unavailability is explicit in the new bundle rather than a FLOW
            # prerequisite; when ready, retain the normal before/after fence.
            generation = None
    if flow_root and not include_preferences and callable(getattr(flow_content_repository, "load_flow_content_manifest", None)):
        await _runtime_requested_project_ids(provider, scope_key=scope_key, user=user, requested_project_ids=project_ids)
        stored = await flow_content_repository.load_flow_content_manifest(user=user, scope_key=scope_key,
            project_ids=project_ids, source_keys=source_keys, event_scope_keys=event_scope_keys,
            event_sequence=event_sequence, presentation_contract_version=presentation_contract_version, generation=generation, row_content_hash_schema=row_checksum)
        if stored is None:
            raise HTTPException(status_code=404, detail={"code": "runtime_flow_manifest_missing",
                "message": "A fresh complete FLOW transfer is required"})
        return stored
    # A FLOW publication can commit before its notification is delivered.
    # Fence cache hits with the same small authoritative inputs as full-read
    # registration; an unchanged event cursor alone is not data freshness.
    flow_read = None
    if flow_root and callable(getattr(flow_content_repository, "capture_flow_content_read", None)):
        flow_read = await flow_content_repository.capture_flow_content_read(user=user, scope_key=scope_key,
            project_ids=project_ids, source_keys=source_keys, event_scope_keys=event_scope_keys,
            event_sequence=event_sequence, presentation_contract_version=presentation_contract_version,
            generation=generation, row_content_hash_schema=row_checksum)
    cache_key = (
        user.org_id,
        permission_identity,
        clean_view,
        scope_key,
        cursor,
        int(limit),
        source_keys,
        project_ids,
        event_scope_keys,
        int(event_sequence),
        presentation_contract_version,
        DISPLAY_DERIVATION_VERSION,
        generation,
        complete_flow,
        flow_bundle,
        flow_parts_identity,
        flow_root,
        row_checksum,
        flow_row_encoding,
        flow_read.input_hash if flow_read is not None else None,
    )
    if flow_parts_identity:
        preferences = normalize_runtime_preferences(clean_view, preferences)
        cache_key = (flow_parts_identity, canonical_content_hash(preferences), cache_key)
    async def materialize():
        payload = await _runtime_complete_snapshot_payload(
            provider,
            view_key=view_key,
            scope_key=scope_key,
            user=user,
            cursor=cursor,
            limit=limit,
            source_keys=source_keys,
            project_ids=project_ids,
            preferences={},
            event_sequence=event_sequence,
            presentation_contract_version=presentation_contract_version,
            complete_flow=complete_flow,
            independent_flow_financial=flow_bundle,
        )
        def finalize():
            compact = _compact_runtime_payload(clean_view, payload)
            if flow_bucket_rows:
                from .runtime_snapshot_transfer import bind_flow_data_revision

                compact = bind_flow_data_revision(compact)
            if flow_root:
                from costflow.services.flow_bucket_hash import (
                    TEMPLATE_ROW_SCHEMA,
                    TEMPLATE_ROWS_SCHEMA,
                    FlowBucketIndex,
                    bundle_root_context,
                )

                if row_checksum == TEMPLATE_ROWS_SCHEMA:
                    compact = {**compact, "row_hash_schema": TEMPLATE_ROW_SCHEMA}

                root_revision = str(compact.get("projection_revision") or "").strip()
                if not root_revision:
                    raise ReadModelUnavailable("FLOW root revision is missing")
                context = bundle_root_context({"scope_key": scope_key, "view_key": clean_view,
                                               "revision": root_revision}, compact)
                buckets = FlowBucketIndex(context, compact["rows"])
                if flow_bucket_rows:
                    from .runtime_snapshot_transfer import bind_flow_bucket_row_hash

                    binding = {"scope_key": scope_key, "view_key": clean_view, "revision": root_revision}
                    compact = bind_flow_bucket_row_hash(binding, compact, buckets.manifest())
                    buckets = buckets.changed(context=bundle_root_context(binding, compact))
                return compact, buckets.root, buckets
            return compact, canonical_snapshot_content_hash(compact), None

        payload, content_hash, buckets = await run_in_threadpool(finalize)
        metadata = (payload.get("presentation") or {}).get("metadata") or {}
        if guarded_view and callable(project_barrier) and (generation is not None or metadata.get("financial_contract") is not None):
            current_generation = await run_in_threadpool(lambda: project_barrier(query))
            if current_generation != generation:
                raise ReadModelUnavailable("project generation changed during runtime read")
        revision = (
            str(payload.get("projection_revision") if isinstance(payload, dict) else "").strip()
            or f"{view_key}:{event_sequence}:{content_hash[:16]}"
        )
        generated_at = str(payload.get("generated_at") if isinstance(payload, dict) else "")
        materialized = (payload, content_hash, revision, generated_at)
        if flow_bundle:
            from .runtime_snapshot_transfer import FLOW_BUNDLE_GZIP_KEY, encode_flow_bundle

            paging = payload.get("paging") or {}
            metadata = RuntimeSnapshotCache._manifest(materialized)[0]
            binding = RuntimeSnapshotEnvelope(
                view_key=clean_view, scope_key=scope_key, revision=revision, content_hash=content_hash,
                event_sequence=event_sequence, generated_at=generated_at, state=payload["state"],
                presentation_contract_version=payload["presentation_contract_version"],
                missing_requirements=payload["missing_requirements"], total_count=payload["total_count"],
                full_content_hash=str(paging.get("full_content_hash") or ""),
                logical_hash=str(paging.get("logical_hash") or ""), next_cursor="",
                authoritative_footer=dict((payload.get("presentation") or {}).get("metadata", {}).get("authoritative_footer") or {}),
                payload=None,
            ).model_dump(mode="json", exclude={"payload"})
            if flow_root:
                binding["content_hash_schema"] = "flow_bucket_root.v1"
            registration = None
            before_end = None
            if flow_read is not None:
                from anyio import from_thread

                from costflow.services.flow_bucket_hash import bundle_root_context

                # Encoding reads the already-built immutable candidate while
                # PostgreSQL fences and registers the same root. No end frame
                # can leave the worker until that registration has succeeded.
                registration = asyncio.create_task(flow_content_repository.register_flow_content_read(flow_read,
                    context=bundle_root_context(binding, payload), index=buckets, snapshot_metadata=metadata))

                async def require_registration():
                    await registration

                def before_end():
                    from_thread.run(require_registration)

            try:
                if flow_parts_identity:
                    if registration is not None:
                        await registration
                    from .runtime_snapshot_parts import _index

                    # Build and retain the compact part index under the same freshness
                    # fence and construction slot as the rows, including on a retry.
                    del buckets
                    indexed_payload = {**payload, "preferences": preferences}
                    return await run_in_threadpool(
                        _index, (indexed_payload, content_hash, revision, generated_at),
                        clean_view, scope_key, event_sequence, blocks=flow_parts_blocks,
                    )
                encoded = await run_in_threadpool(lambda: encode_flow_bundle(
                    binding, payload, bucket_index=buckets, row_encoding=flow_row_encoding,
                    **({"before_end": before_end} if before_end is not None else {}),
                    **({"on_chunk": flow_chunk_sink} if flow_chunk_sink is not None else {})))
            finally:
                if registration is not None:
                    if not registration.done():
                        registration.cancel()
                    await asyncio.gather(registration, return_exceptions=True)
            return {**metadata, FLOW_BUNDLE_GZIP_KEY: encoded}, content_hash, revision, generated_at
        if complete_flow:
            from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, encode_published_payload

            metadata = RuntimeSnapshotCache._manifest(materialized)[0]
            encoded = await run_in_threadpool(lambda: encode_published_payload(payload))
            return {**metadata, PAYLOAD_GZIP_KEY: encoded}, content_hash, revision, generated_at
        return materialized

    if flow_parts_identity:
        # Scope and revision checks consume the same desktop request budget.
        # Enter the cache even if the deadline just expired: a hit is immediate
        # and a miss starts a shielded build before the first suspension.
        try:
            async with asyncio.timeout_at(flow_parts_deadline):
                return await cache.get_or_load(cache_key, materialize, use="flow_parts")
        except TimeoutError as exc:
            raise HTTPException(503, detail={"code": "runtime_transfer_pending"},
                                headers={"Retry-After": "3"}) from exc
    cache_reader = cache.get_or_load if include_preferences else cache.get_manifest_or_load
    payload, content_hash, revision, generated_at = await cache_reader(cache_key, materialize)
    if include_preferences:
        # Hashing already excludes preferences. Keep the large immutable row set
        # shared and attach only this request's own small preference envelope.
        payload = {**payload, "preferences": normalize_runtime_preferences(clean_view, preferences)}
    return payload, content_hash, revision, generated_at


def _requested_presentation_contract_version(request: Request) -> str:
    """Negotiate additively: released clients omit the capability and receive v1."""

    requested = str(
        request.headers.get("x-costflow-presentation-contract") or ""
    ).strip()
    if not requested:
        return LEGACY_PRESENTATION_CONTRACT_VERSION
    if requested not in SUPPORTED_PRESENTATION_CONTRACT_VERSIONS:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "presentation_contract_unsupported",
                "message": f"unsupported presentation contract {requested!r}",
            },
        )
    return requested


async def _require_user(
    request: Request,
    authorization: str = Header(default=""),
    actor_session_id: str = Header(default="", alias="X-CostFlow-Actor-Session-Id"),
) -> UserContext:
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail={"code": "missing_bearer_token", "message": "missing bearer token"},
        )
    backend: AuthBackend = request.app.state.auth_backend
    token = authorization.split(" ", 1)[1].strip()
    if token.startswith(LARK_TOKEN_PREFIX):
        lark = request.app.state.lark_login
        if lark is None:
            raise HTTPException(status_code=401, detail={"code": "lark_login_disabled", "message": "Lark login is disabled"})
        try:
            user = await lark.authenticate(token, actor_session_id)
        except AuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from None
        request.state.lark_authenticated = True
    else:
        try:
            user = await backend.user_from_bearer(token)
        except AuthBackendUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "auth_backend_unavailable", "message": str(exc)},
            ) from exc
        except AuthError as exc:
            raise HTTPException(
                status_code=401,
                detail={"code": "invalid_token", "message": str(exc)},
            ) from exc
    expected_user = str(request.headers.get("X-CostFlow-Expected-User-Id") or "").strip()
    if expected_user and expected_user != user.user_id:
        raise HTTPException(status_code=401, detail={"code": "account_changed", "message": "request belongs to a different signed-in account"})
    checker: SessionChecker = request.app.state.session_checker
    try:
        await checker.require_active(user=user, session_id=actor_session_id)
    except SessionCheckError as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    if getattr(request.state, "lark_authenticated", False):
        if not await lark.store.touch_session(actor_session_id, user.user_id, lark.clock()):
            raise HTTPException(status_code=401, detail={"code": "session_revoked", "message": "Lark session is no longer active"})
        if user.role == PENDING_ROLE and request.url.path not in {"/auth/me", "/auth/logout"}:
            raise HTTPException(status_code=403, detail={"code": "lark_permissions_pending", "message": "Signed in; business permissions await configuration"})
        if (
            user.role == "guest"
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and (request.method, request.url.path) not in {
                ("POST", "/auth/logout"),
                ("POST", "/read-models/project-mappings/batch"),
                ("POST", "/runtime/snapshots/parts"),
                ("POST", "/runtime/business-edition/records"),
                ("POST", "/diagnostics/client-errors"),
            }
        ):
            # Lark guests stay read-only even if a legacy per-user rule permits a write.
            raise HTTPException(status_code=403, detail={"code": "lark_read_only", "message": "This department has read-only business access"})
    security: AccountSecurityStore = request.app.state.account_security
    forced = await security.requires_password_change(
        user_id=user.user_id,
        token_flag=user.force_password_change,
    )
    if forced:
        user = user.model_copy(update={"force_password_change": True})
        if request.url.path not in FORCED_PASSWORD_CHANGE_PATHS:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "password_change_required",
                    "message": "change password before accessing business data",
                },
            )
    return user


def create_app(
    settings: Settings | None = None,
    *,
    auth_backend: AuthBackend | None = None,
    impact_graph: ImpactGraph | None = None,
    repository: BusinessRepository | None = None,
    read_model_provider: ReadModelProvider | None = None,
    session_checker: SessionChecker | None = None,
    account_security: AccountSecurityStore | None = None,
    change_event_store: ChangeEventStore | None = None,
    import_lifecycle_store: PostgresImportLifecycleStore | None = None,
    secure_import_apply: Callable[[Any, Any, str], Awaitable[dict[str, Any]]] | None = None,
    lark_login: LarkLoginService | None = None,
    reviewed_contract_lots: object | None = None,
) -> FastAPI:
    from .deferred_project_publication import (
        deferred_publication_enabled,
        financial_generation_read_scope,
    )

    deferred_publication_enabled()  # Reject misspelled policy before accepting requests.
    settings = settings or Settings.from_env()
    configured_reviewed_lots = settings.reviewed_lot_registry()
    if configured_reviewed_lots is not None:
        if reviewed_contract_lots is not None:
            raise ValueError("reviewed_lot_deployment_keyword_conflict")
        reviewed_contract_lots = configured_reviewed_lots
    _validate_production_settings(settings)
    graph = impact_graph or ImpactGraph()
    app = FastAPI(
        title="CostFlow Business API",
        version=settings.api_version,
        docs_url="/docs" if settings.enable_docs else None,
        redoc_url="/redoc" if settings.enable_docs else None,
        openapi_url="/openapi.json" if settings.enable_docs else None,
    )
    app.state.settings = settings
    app.state.auth_backend = auth_backend or SupabaseAuthBackend(settings)
    app.state.owns_auth_backend = auth_backend is None
    app.state.impact_graph = graph
    supplied_pool = getattr(repository, "_pool", None) if repository is not None else None
    app.state.async_postgres_pool = supplied_pool or (
        AsyncPostgresPool(
            settings.business_db_dsn,
            min_size=settings.postgres_async_pool_min_size,
            max_size=settings.postgres_async_pool_max_size,
            timeout_seconds=settings.postgres_async_pool_timeout_seconds,
        )
        if settings.business_db_dsn
        else None
    )
    app.state.lark_login = None
    if settings.lark_login_enabled:
        if lark_login is not None:
            if settings.is_production:
                raise RuntimeError("production Lark login requires the default persistent server wiring")
            app.state.lark_login = lark_login
        else:
            if app.state.async_postgres_pool is None:
                raise RuntimeError("Lark login requires PostgreSQL persistence")
            app.state.lark_login = LarkLoginService(
                LarkProvider(LarkSettings.from_env()), PostgresLarkStore(app.state.async_postgres_pool)
            )
        app.include_router(create_lark_router(app.state.lark_login))
        app.router.add_event_handler("shutdown", app.state.lark_login.close)
    app.state.repository = repository or _default_repository(
        settings,
        connection_pool=app.state.async_postgres_pool,
    )
    # Owner-reviewed deployment injection only. No HTTP field or approval
    # boolean selects these independently pinned server evidence files.
    from costflow.services.reviewed_contract_lots import ReviewedLotRegistry
    if getattr(app.state.repository, "_reviewed_contract_lots", None) is not None:
        raise ValueError("reviewed_lot_repository_already_configured")
    if reviewed_contract_lots is not None:
        if type(reviewed_contract_lots) is not ReviewedLotRegistry:
            raise ValueError("reviewed_lot_bootstrap_type_invalid")
        reviewed_contract_lots.read()  # Fail before serving any request.
        app.state.repository._reviewed_contract_lots = reviewed_contract_lots
    from .source_refresh import FEATURE as REFRESH_FEATURE
    from .source_refresh import PostgresSourceRefresh, RefreshRejected

    app.state.source_refresh = None
    if settings.lark_refresh_generations_enabled or REFRESH_FEATURE in settings.features:
        app.state.source_refresh = getattr(app.state.repository, "source_refresh", None)
        if app.state.source_refresh is None and app.state.async_postgres_pool is not None:
            app.state.source_refresh = PostgresSourceRefresh(app.state.async_postgres_pool)
    if app.state.source_refresh is not None or hasattr(app.state.repository, "source_refresh"):
        app.state.repository.source_refresh = app.state.source_refresh
    app.state.read_model_provider = read_model_provider or _default_read_model_provider(settings)
    app.state.session_checker = session_checker or _default_session_checker(
        settings,
        connection_pool=app.state.async_postgres_pool,
    )
    app.state.account_security = account_security or _default_account_security(
        settings,
        connection_pool=app.state.async_postgres_pool,
    )
    app.state.change_event_store = change_event_store or (
        PostgresChangeEventStore(
            settings.business_db_dsn,
            connection_pool=app.state.async_postgres_pool,
        )
        if settings.business_db_dsn
        else InMemoryChangeEventStore()
    )
    app.state.runtime_snapshot_cache = RuntimeSnapshotCache()
    app.state.flow_projection_warm_task = None
    app.state.flow_projection_warm_lock = asyncio.Lock()
    if app.state.async_postgres_pool is not None:
        for component in (
            app.state.repository,
            app.state.session_checker,
            app.state.account_security,
            app.state.change_event_store,
        ):
            if hasattr(component, "_pool"):
                object.__setattr__(component, "_pool", app.state.async_postgres_pool)

    async def close_postgres_pools() -> None:
        try:
            warm_task = app.state.flow_projection_warm_task
            if warm_task is not None:
                try:
                    await warm_task
                except Exception:
                    pass
            close = getattr(app.state.read_model_provider, "close", None)
            if callable(close):
                await run_in_threadpool(close)
        finally:
            try:
                auth_close = getattr(app.state.auth_backend, "close", None)
                if app.state.owns_auth_backend and callable(auth_close):
                    await asyncio.wait_for(
                        auth_close(),
                        timeout=settings.request_timeout_seconds,
                    )
            finally:
                async_pool = app.state.async_postgres_pool
                if async_pool is not None:
                    await async_pool.close()

    async def start_flow_projection_warm(*, retry_failed: bool) -> asyncio.Task | None:
        warm_flow = getattr(app.state.read_model_provider, "warm_flow_projection", None)
        if not callable(warm_flow):
            return None
        async with app.state.flow_projection_warm_lock:
            existing = app.state.flow_projection_warm_task
            if existing is not None:
                if not existing.done():
                    return existing
                if not retry_failed:
                    return existing
                if not existing.cancelled() and existing.exception() is None:
                    return existing
            event_sequence = await app.state.change_event_store.latest_event_sequence(
                scope_key=ORG_SCOPE_KEY,
                scope_keys=(ORG_SCOPE_KEY,),
            )
            task = asyncio.create_task(
                run_in_threadpool(lambda: warm_flow(event_sequence=int(event_sequence))),
                name="costflow-flow-projection-warm",
            )
            app.state.flow_projection_warm_task = task
            return task

    async def open_read_model_pool() -> None:
        open_provider = getattr(app.state.read_model_provider, "open", None)
        if callable(open_provider):
            await run_in_threadpool(open_provider)

    async def await_flow_projection_warm(view_key: str) -> None:
        if canonical_view_key(view_key) != "flow":
            return
        warm_task = app.state.flow_projection_warm_task
        if warm_task is None:
            warm_task = await start_flow_projection_warm(retry_failed=False)
        if warm_task is None:
            return
        try:
            await warm_task
        except Exception:
            retry_task = await start_flow_projection_warm(retry_failed=True)
            try:
                if retry_task is not None:
                    await retry_task
            except Exception as retry_exc:
                raise ReadModelUnavailable("flow projection warm-up failed") from retry_exc

    app.router.add_event_handler("startup", open_read_model_pool)
    app.router.add_event_handler("shutdown", close_postgres_pools)
    app.state.import_lifecycle_store = import_lifecycle_store
    if app.state.import_lifecycle_store is None and settings.is_production:
        app.state.import_lifecycle_store = PostgresImportLifecycleStore(
            settings.business_db_dsn,
            connection_pool=app.state.async_postgres_pool,
        )
    if app.state.async_postgres_pool is not None and hasattr(
        app.state.import_lifecycle_store, "_pool"
    ):
        object.__setattr__(
            app.state.import_lifecycle_store,
            "_pool",
            app.state.async_postgres_pool,
        )

    async def secure_import_revision(import_request: ImportRequest) -> int:
        repository: BusinessRepository = app.state.repository
        source_key = SOURCE_IMPORT_TYPES.get(import_request.import_type)
        if source_key:
            return await repository.source_revision(
                source_kind="source_rows", source_key=source_key
            )
        return await repository.source_revision(
            source_kind="file_import", source_key=import_request.import_type
        )

    app.state.scheduled_original_import_authorizer = None
    native_enabled = os.environ.get("BUSINESS_API_NATIVE_APPROVAL_RUNTIME_ENABLED", "0") == "1"
    if (native_enabled or os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_RUNTIME_ENABLED", "0") == "1"
            or os.environ.get("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "0") == "1"):
        from .api_source_nightly_schedule import ApiSourceNightlySchedule
        from .postgres_repository import PostgresBusinessRepository
        if (not isinstance(app.state.repository, PostgresBusinessRepository)
                or app.state.import_lifecycle_store is None):
            raise RuntimeError("backend_source_import_binding_required")
        backend = app.state.auth_backend
        master_enabled = os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_RUNTIME_ENABLED", "0") == "1"
        sfh_enabled = os.environ.get("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "0") == "1"
        master_reader = getattr(backend, "current_user_by_id", None)
        sfh_reader = getattr(backend, "current_sfh_user_by_id", None)
        native_readers = {}
        if native_enabled:
            from functools import partial

            native_reader = getattr(backend, "current_native_user_by_id", None)
            if not callable(native_reader) or getattr(backend, "native_identity_reader_ready", False) is not True:
                raise RuntimeError("native_approval_identity_reader_unwired")
            native_readers = {source: partial(native_reader, source) for source in ("payment", "speed_lark")}
        if sfh_enabled:
            sources = getattr(backend, "current_identity_source_ids", frozenset())
            if type(sources) not in {set, frozenset} or "sfh_contracts" not in sources or not callable(sfh_reader):
                raise RuntimeError("source_contract_identity_scope_unwired")
            if getattr(backend, "sfh_identity_reader_ready", False) is not True:
                raise RuntimeError("source_contract_identity_reader_unwired")
        if master_enabled and (not callable(master_reader)
                or getattr(backend, "current_identity_reader_ready", True) is not True):
            raise RuntimeError("backend_current_identity_unwired")

        def bind_current_reader(reader):
            async def current_user(user_id):
                current = await reader(user_id)
                if not isinstance(current, UserContext) or current.user_id != user_id:
                    return None
                forced = await app.state.account_security.requires_password_change(
                    user_id=current.user_id, token_flag=current.force_password_change)
                return current.model_copy(update={"force_password_change": True}) if forced else current
            return current_user

        app.state.scheduled_original_import_authorizer = ApiSourceNightlySchedule(
            app.state.repository._pool, repository=app.state.repository, impact_graph=graph,
            current_actor_resolver=bind_current_reader(master_reader) if master_enabled else None,
            sfh_actor_resolver=bind_current_reader(sfh_reader) if sfh_enabled else None,
            native_actor_resolvers={source: bind_current_reader(reader) for source, reader in native_readers.items()},
        ).require_backend_import_authorization
    app.state.secure_import_service = SecureImportService(
        repository=app.state.repository,
        org_id=ORG_ID,
        lifecycle_store=app.state.import_lifecycle_store,
        current_revision=secure_import_revision,
        scheduled_authorizer=app.state.scheduled_original_import_authorizer,
    )
    if isinstance(app.state.read_model_provider, PostgresReadModelProvider):
        app.state.source_data_provider = PostgresSourceDataProvider.from_read_model_provider(
            app.state.read_model_provider
        )
    else:
        app.state.source_data_provider = None
    if app.state.source_data_provider is not None:
        app.include_router(
            create_source_data_router(
                app.state.source_data_provider,
                require_user=_require_user,
                candidate_sources_reader=lambda: _runtime_dropdown_candidate_sources(
                    app.state.read_model_provider,
                    view_key="flow",
                ),
            )
        )
    _validate_production_components(app)
    app.state.login_lockout = (
        app.state.account_security.lockout
        if isinstance(app.state.account_security, InMemoryAccountSecurityStore)
        and settings.login_lockout_enabled
        else None
    )

    @app.middleware("http")
    async def request_context(
        request: Request,
        call_next: Callable[[Request], Awaitable[Any]],
    ) -> Any:
        request.state.operation_id = _request_id(request.headers.get("x-costflow-operation-id"))
        request.state.diagnostics_id = _request_id(request.headers.get("x-costflow-diagnostics-id"))
        is_secure_file_import = request.method == "POST" and request.url.path == "/imports/files"
        from .request_limits import bounded_request_body, request_body_limit

        body = b"" if is_secure_file_import else await bounded_request_body(request,
            request_body_limit(request.method, request.url.path, settings.max_request_body_bytes))
        if body is None:
            response = _json_error(
                request,
                413,
                code="request_body_too_large",
                message="request body exceeds configured limit",
            )
        if "response" not in locals() and request.url.path not in VERSION_EXEMPT_PATHS:
            client_version = request.headers.get("x-costflow-client-version", "")
            if not client_version:
                response = _json_error(
                    request,
                    426,
                    code="client_version_required",
                    message="X-CostFlow-Client-Version header is required",
                )
            elif _is_version_older(client_version, settings.min_client_version):
                response = _json_error(
                    request,
                    426,
                    code="client_version_unsupported",
                    message=f"client {client_version} is older than {settings.min_client_version}",
                )
            else:
                response = await call_next(request)
        elif "response" not in locals():
            response = await call_next(request)
        response.headers["X-CostFlow-Operation-Id"] = request.state.operation_id
        response.headers["X-CostFlow-Diagnostics-Id"] = request.state.diagnostics_id
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail
        extra: dict[str, Any] = {}
        if isinstance(detail, dict):
            code = str(detail.get("code") or "http_error")
            message = str(detail.get("message") or detail)
            extra = {
                key: detail[key]
                for key in (
                    "current_value",
                    "current_revision",
                    "modified_by",
                    "modified_at",
                    "entity_key",
                    "login_status",
                )
                if key in detail
            }
        else:
            code = "http_error"
            message = str(detail)
        return _json_error(
            request,
            exc.status_code,
            code=code,
            message=message,
            headers=getattr(exc, "headers", None),
            extra=extra,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _json_error(
            request, 422, code="validation_error", message="request validation failed"
        )

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        response = _json_error(
            request,
            500,
            code="internal_error",
            message="internal server error",
            retryable=True,
        )
        # Starlette reraises after sending this response; Uvicorn closes HTTP/1.
        # Declare that before clients return the socket to a keep-alive pool.
        if request.scope.get("http_version") in {"1.0", "1.1"}:
            response.headers["Connection"] = "close"
        return response

    @app.get("/health", response_model=HealthInfo)
    async def health() -> HealthInfo:
        return HealthInfo(
            ok=True,
            service=settings.service_name,
            configured=bool(settings.supabase_url and settings.supabase_anon_key),
            api_version=settings.api_version,
        )

    @app.get("/ready", response_model=HealthInfo)
    async def ready() -> HealthInfo:
        if settings.is_production:
            try:
                await _require_postgres_ready(app.state.async_postgres_pool)
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail={"code": "production_database_not_ready", "message": str(exc)},
                ) from exc
        if settings.lark_refresh_generations_enabled or REFRESH_FEATURE in settings.features:
            store = app.state.source_refresh
            if store is None or not await store.available():
                raise HTTPException(503, detail={"code": "source_refresh_schema_not_ready"})
        return HealthInfo(
            ok=True,
            service=settings.service_name,
            configured=bool(settings.supabase_url and settings.supabase_anon_key),
            api_version=settings.api_version,
        )

    @app.get("/meta/version", response_model=VersionInfo)
    async def version() -> VersionInfo:
        features = list(settings.features)
        if settings.lark_refresh_generations_enabled and REFRESH_FEATURE not in features:
            features.append(REFRESH_FEATURE)
        if REFRESH_FEATURE in features:
            store = app.state.source_refresh
            try:
                ready = store is not None and await store.available()
            except Exception:
                ready = False
            if not ready:
                features.remove(REFRESH_FEATURE)
        return VersionInfo(
            service=settings.service_name,
            api_version=settings.api_version,
            min_client_version=settings.min_client_version,
            features=features,
        )

    @app.get("/admin/read-model-metrics")
    async def read_model_metrics(
        user: UserContext = Depends(_require_user),
    ) -> dict[str, Any]:
        _require_admin_access(user, feature="read-model metrics")
        provider: ReadModelProvider = app.state.read_model_provider
        snapshot = getattr(provider, "metrics_snapshot", None)
        async_pool = app.state.async_postgres_pool
        async_pool_metrics = (
            dict(vars(async_pool.metrics_snapshot())) if async_pool is not None else {}
        )
        if not callable(snapshot):
            return {
                "ok": True,
                "available": False,
                "metrics": {},
                "async_pool_metrics": async_pool_metrics,
            }
        metrics = await run_in_threadpool(snapshot)
        return {
            "ok": True,
            "available": True,
            "metrics": dict(vars(metrics)),
            "async_pool_metrics": async_pool_metrics,
        }

    @app.post("/auth/login", response_model=TokenResponse)
    async def login(body: LoginRequest, request: Request) -> TokenResponse:
        backend: AuthBackend = request.app.state.auth_backend
        lockout: LoginLockoutStore | None = request.app.state.login_lockout
        ip_address = _client_ip(request, settings)
        security: AccountSecurityStore = request.app.state.account_security
        if isinstance(security, InMemoryAccountSecurityStore) and security.lockout is not lockout:
            security = InMemoryAccountSecurityStore(lockout) if lockout is not None else security
        if settings.login_lockout_enabled:
            decision = await security.check_lock(username=body.username, ip_address=ip_address)
            if decision.locked:
                await _record_auth_diagnostic(
                    request,
                    username=body.username,
                    outcome="locked",
                    severity="warning",
                    message="login temporarily locked",
                    retry_after_seconds=decision.retry_after_seconds,
                )
                raise HTTPException(
                    status_code=429,
                    detail={
                        "code": "login_temporarily_locked",
                        "message": "too many failed login attempts; retry later",
                        "login_status": decision.login_status(),
                    },
                    headers={"Retry-After": str(decision.retry_after_seconds)},
                )
        try:
            token = await backend.sign_in(body.username, body.password)
        except AuthBackendUnavailable as exc:
            await _record_auth_diagnostic(
                request,
                username=body.username,
                outcome="unavailable",
                severity="warning",
                message="authentication backend unavailable",
            )
            raise HTTPException(
                status_code=503,
                detail={"code": "auth_backend_unavailable", "message": str(exc)},
            ) from exc
        except AuthError as exc:
            login_status = {}
            if settings.login_lockout_enabled:
                decision = await security.record_failure(
                    username=body.username, ip_address=ip_address
                )
                login_status = decision.login_status()
                if decision.locked:
                    await _record_auth_diagnostic(
                        request,
                        username=body.username,
                        outcome="locked",
                        severity="warning",
                        message="login temporarily locked",
                        retry_after_seconds=decision.retry_after_seconds,
                    )
                    raise HTTPException(
                        status_code=429,
                        detail={
                            "code": "login_temporarily_locked",
                            "message": "too many failed login attempts; retry later",
                            "login_status": decision.login_status(),
                        },
                        headers={"Retry-After": str(decision.retry_after_seconds)},
                    ) from exc
            await _record_auth_diagnostic(
                request,
                username=body.username,
                outcome="rejected",
                severity="warning",
                message="login rejected",
            )
            raise HTTPException(
                status_code=401,
                detail={"code": "login_rejected", "message": "username or password is incorrect",
                        "login_status": login_status},
            ) from exc
        if settings.login_lockout_enabled:
            await security.record_success(username=body.username, ip_address=ip_address)
        await _record_auth_diagnostic(
            request,
            username=body.username,
            outcome="succeeded",
            severity="info",
            message="login succeeded",
        )
        return token

    @app.get("/auth/me", response_model=UserContext)
    async def me(user: UserContext = Depends(_require_user), edition_key_id: str = "") -> UserContext | JSONResponse:
        if edition_key_id and user.role != PENDING_ROLE:
            from .business_editions import login_edition_key

            try:
                enrollment = login_edition_key(user, edition_key_id)
            except HTTPException:
                enrollment = None  # The normal login still succeeds if the edition is unavailable.
            if enrollment is not None:
                return JSONResponse({**user.model_dump(), "business_edition": enrollment},
                                    headers={"Cache-Control": "private, no-store"})
        return user

    @app.post("/auth/password")
    async def change_password(
        body: PasswordChangeRequest,
        request: Request,
        authorization: str = Header(default=""),
        actor_session_id: str = Header(default="", alias="X-CostFlow-Actor-Session-Id"),
        user: UserContext = Depends(_require_user),
    ) -> dict[str, bool]:
        operation_id, diagnostics_id = _ids(request)
        token = (
            authorization.split(" ", 1)[1].strip()
            if authorization.lower().startswith("bearer ")
            else ""
        )
        backend: AuthBackend = request.app.state.auth_backend
        try:
            verified = await backend.verify_password_change(
                token,
                body.current_password,
                body.new_password,
            )
        except AuthBackendUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "auth_backend_unavailable",
                    "message": "password service is unavailable",
                },
            ) from exc
        except AuthError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={
                    "code": exc.code,
                    "message": "password change was rejected",
                },
            ) from exc
        if verified.user_id != user.user_id:
            raise HTTPException(
                status_code=401,
                detail={
                    "code": "invalid_token",
                    "message": "password change identity does not match the active session",
                },
            )
        security: AccountSecurityStore = request.app.state.account_security
        try:
            restore_force_password_change = await security.begin_password_change(
                user_id=user.user_id,
                current_session_id=actor_session_id,
                token_force_password_change=user.force_password_change,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "password_change_security_unavailable",
                    "message": "account security state is unavailable; password was not changed",
                },
            ) from exc
        try:
            await backend.apply_password_change(token, body.new_password, verified)
        except AuthBackendUnavailable as exc:
            # A transport failure cannot prove whether GoTrue committed the write.
            # Keep the durable forced state and revoked peer sessions fail-closed.
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "password_change_outcome_unknown",
                    "message": "password service did not confirm the change outcome",
                },
            ) from exc
        except AuthError as exc:
            try:
                await security.abort_password_change(
                    user_id=user.user_id,
                    restore_force_password_change=restore_force_password_change,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                )
            except Exception as abort_exc:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "password_change_security_pending",
                        "message": "password was rejected but account security restoration is pending",
                    },
                ) from abort_exc
            raise HTTPException(
                status_code=exc.status_code,
                detail={
                    "code": exc.code,
                    "message": "password change was rejected",
                },
            ) from exc
        try:
            await security.complete_password_change(
                user_id=user.user_id,
                current_session_id=actor_session_id,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "password_changed_security_pending",
                    "message": "password changed but account security finalization is pending",
                },
            ) from exc
        return {"ok": True}

    @app.post("/auth/logout")
    async def logout(
        request: Request,
        actor_session_id: str = Header(default="", alias="X-CostFlow-Actor-Session-Id"),
        user: UserContext = Depends(_require_user),
    ) -> dict[str, bool]:
        if getattr(request.state, "lark_authenticated", False):
            await request.app.state.lark_login.store.end_session(actor_session_id, user.user_id)
        checker: SessionChecker = request.app.state.session_checker
        try:
            await checker.end_session(user=user, session_id=actor_session_id)
        except SessionCheckError as exc:
            raise HTTPException(
                status_code=401,
                detail={"code": exc.code, "message": exc.message},
            ) from exc
        await _record_auth_diagnostic(
            request,
            username=user.display_name or user.user_id,
            outcome="logout",
            severity="info",
            message="logout",
        )
        return {"ok": True}

    @app.get("/impact/manifest", response_model=ImpactManifest)
    async def impact_manifest(_: UserContext = Depends(_require_user)) -> ImpactManifest:
        active_graph: ImpactGraph = app.state.impact_graph
        return active_graph.manifest()

    from .business_editions import create_business_edition_router
    from .desktop_record_reads import create_record_router
    from .runtime_snapshot_parts import create_snapshot_parts_router

    app.include_router(create_business_edition_router(_require_user))
    app.include_router(create_record_router(_require_user))
    app.include_router(create_snapshot_parts_router(_require_user))

    @app.get("/runtime/snapshots/manifest", response_model=RuntimeSnapshotManifest)
    async def runtime_snapshot_manifest(
        request: Request,
        view_key: str,
        scope_key: str = ORG_SCOPE_KEY,
        cursor: str = "",
        limit: int = Query(default=1000, ge=1, le=1000),
        complete_flow: bool = False,
        source_keys: list[str] = Query(default_factory=list),
        project_ids: list[str] = Query(default_factory=list),
        user: UserContext = Depends(_require_user),
    ) -> RuntimeSnapshotManifest:
        bundle_protocol = request.headers.get("X-CostFlow-Flow-Bundle", "")
        row_encoding = request.headers.get("X-CostFlow-Flow-Row-Encoding", "normalized-row-arrays.v3")
        if bundle_protocol and (bundle_protocol != "flow_bundle.v1" or view_key != "flow" or not complete_flow or cursor):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_bundle_request"})
        if row_encoding not in {"normalized-row-arrays.v3", "normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"} or (
                "X-CostFlow-Flow-Row-Encoding" in request.headers and not bundle_protocol):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_row_encoding_request"})
        root_protocol = request.headers.get("X-CostFlow-Flow-Root", "")
        row_protocol = request.headers.get("X-CostFlow-Flow-Row-Hash", "")
        if row_protocol and (row_protocol not in {"flow_row_buckets.v1", "flow_template_row_buckets.v1"} or not root_protocol):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_row_hash_request"})
        if root_protocol and (root_protocol != "flow_bucket_root.v1" or view_key != "flow" or not complete_flow or cursor):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_content_root_request"})
        presentation_contract_version = _requested_presentation_contract_version(request)
        scope = _require_runtime_scope_access(scope_key, user)
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            # Complete reads build their own consistent inventory. Warming the
            # legacy organization pages first duplicates that scan and cache.
            if presentation_contract_version != PRESENTATION_CONTRACT_VERSION and not complete_flow:
                await await_flow_projection_warm(view_key)
            event_store: ChangeEventStore = app.state.change_event_store
            event_scope_keys = await _runtime_event_scope_keys(
                provider,
                scope_key=scope,
                user=user,
                project_ids=tuple(project_ids),
            )
            # Capture the durable cursor before reading the projection.  If a
            # projection event commits during the read, SSE will replay it
            # after this older cursor instead of silently skipping it.
            event_sequence = await event_store.latest_event_sequence(
                scope_key=scope,
                scope_keys=event_scope_keys,
            )
            with financial_generation_read_scope(enabled=bool(root_protocol) or canonical_view_key(view_key) == "cost_summary"):
                payload, content_hash, projection_revision, generated_at = await _runtime_materialized_snapshot(
                    app.state.runtime_snapshot_cache,
                    provider,
                    view_key=view_key,
                    scope_key=scope,
                    user=user,
                    event_sequence=event_sequence,
                    event_scope_keys=tuple(event_scope_keys),
                    cursor=cursor,
                    limit=limit,
                    source_keys=tuple(source_keys),
                    project_ids=tuple(project_ids),
                    presentation_contract_version=presentation_contract_version,
                    include_preferences=False,
                    complete_flow=complete_flow,
                    flow_bundle=bool(root_protocol or bundle_protocol),
                    flow_row_encoding=row_encoding,
                    flow_root=bool(root_protocol),
                    flow_bucket_rows=bool(row_protocol),
                    flow_row_hash_schema=row_protocol,
                    flow_content_repository=app.state.repository,
                    project_facts_schema=request.headers.get("X-CostFlow-Project-Facts", "project_facts.v1"),
                )
        except (ReadModelUnavailable, InvalidReadModelCursor) as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": getattr(exc, "code", "runtime_snapshot_unavailable"), "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_runtime_snapshot", "message": str(exc)},
            ) from exc
        presentation = payload.get("presentation") if isinstance(payload, dict) else None
        metadata = presentation.get("metadata") if isinstance(presentation, dict) else None
        authoritative_footer = (
            dict(metadata.get("authoritative_footer") or {})
            if isinstance(metadata, dict)
            else {}
        )
        manifest = RuntimeSnapshotManifest(
            scope_key=scope,
            preferences=dict(payload.get("preferences") or {}) if view_key == "project_facts" else {},
            revision=projection_revision,
            content_hash=content_hash,
            event_sequence=event_sequence,
            generated_at=generated_at,
            state=str(payload.get("state") or "incomplete"),
            presentation_contract_version=str(
                payload.get("presentation_contract_version") or ""
            ),
            missing_requirements=list(payload.get("missing_requirements") or ()),
            total_count=int(payload.get("total_count") or 0),
            full_content_hash=str(
                (payload.get("paging") or {}).get("full_content_hash") or ""
            ),
            logical_hash=str((payload.get("paging") or {}).get("logical_hash") or ""),
            next_cursor=str((payload.get("paging") or {}).get("next_cursor") or ""),
            authoritative_footer=authoritative_footer,
            projections=[
                RuntimeProjectionManifest(
                    view_key=str(view_key),
                    preferences=dict(payload.get("preferences") or {}) if view_key == "project_facts" else {},
                    revision=projection_revision,
                    content_hash=content_hash,
                    event_sequence=event_sequence,
                    state=str(payload.get("state") or "incomplete"),
                    presentation_contract_version=str(
                        payload.get("presentation_contract_version") or ""
                    ),
                    missing_requirements=list(payload.get("missing_requirements") or ()),
                    total_count=int(payload.get("total_count") or 0),
                    full_content_hash=str(
                        (payload.get("paging") or {}).get("full_content_hash") or ""
                    ),
                    logical_hash=str(
                        (payload.get("paging") or {}).get("logical_hash") or ""
                    ),
                    next_cursor=str(
                        (payload.get("paging") or {}).get("next_cursor") or ""
                    ),
                    authoritative_footer=authoritative_footer,
                )
            ],
        )

        if root_protocol:
            body = manifest.model_dump(mode="json")
            body["content_hash_schema"] = root_protocol
            for projection in body["projections"]:
                projection["content_hash_schema"] = root_protocol
            return JSONResponse(body)
        return manifest

    @app.get("/runtime/flow/preferences")
    async def runtime_flow_preferences(
        scope_key: str = ORG_SCOPE_KEY,
        project_ids: list[str] = Query(default_factory=list),
        user: UserContext = Depends(_require_user),
    ):
        scope = _require_runtime_scope_access(scope_key, user)
        provider = app.state.read_model_provider
        await _runtime_event_scope_keys(provider, scope_key=scope, user=user, project_ids=tuple(project_ids))
        reader = getattr(provider, "user_column_preferences", None)
        value = await run_in_threadpool(lambda: reader(user_id=user.user_id, view_key="flow")) if callable(reader) else {}
        return JSONResponse({"schema_version": "runtime_preferences.v1", "scope_key": scope,
            "view_key": "flow", "preferences": normalize_runtime_preferences("flow", value)},
            headers={"Cache-Control": "private, no-store"})

    @app.get("/runtime/snapshots", response_model=RuntimeSnapshotEnvelope)
    async def runtime_snapshot(
        request: Request,
        view_key: str,
        scope_key: str = ORG_SCOPE_KEY,
        cursor: str = "",
        limit: int = Query(default=1000, ge=1, le=1000),
        complete_flow: bool = False,
        profile_delta_base: str | None = Query(default=None, max_length=64),
        source_keys: list[str] = Query(default_factory=list),
        project_ids: list[str] = Query(default_factory=list),
        user: UserContext = Depends(_require_user),
    ) -> RuntimeSnapshotEnvelope:
        bundle_protocol = request.headers.get("X-CostFlow-Flow-Bundle", "")
        row_encoding = request.headers.get("X-CostFlow-Flow-Row-Encoding", "normalized-row-arrays.v3")
        if (row_encoding not in {"normalized-row-arrays.v3", "normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}
                or ("X-CostFlow-Flow-Row-Encoding" in request.headers and not bundle_protocol)):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_row_encoding_request"})
        root_protocol = request.headers.get("X-CostFlow-Flow-Root", "")
        row_protocol = request.headers.get("X-CostFlow-Flow-Row-Hash", "")
        if row_protocol and (row_protocol not in {"flow_row_buckets.v1", "flow_template_row_buckets.v1"} or not root_protocol):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_row_hash_request"})
        if root_protocol and (root_protocol != "flow_bucket_root.v1" or not bundle_protocol):
            raise HTTPException(status_code=400, detail={"code": "invalid_flow_content_root_request"})
        if bundle_protocol:
            from .runtime_snapshot_transfer import FLOW_BUNDLE_PROTOCOL, accepts_gzip

            if (bundle_protocol != FLOW_BUNDLE_PROTOCOL or view_key != "flow"
                    or not complete_flow or cursor or not accepts_gzip(request.headers.get("accept-encoding", ""))):
                raise HTTPException(status_code=400, detail={"code": "invalid_flow_bundle_request"})
        presentation_contract_version = _requested_presentation_contract_version(request)
        scope = _require_runtime_scope_access(scope_key, user)
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            if presentation_contract_version != PRESENTATION_CONTRACT_VERSION and not complete_flow:
                await await_flow_projection_warm(view_key)
            event_store: ChangeEventStore = app.state.change_event_store
            event_scope_keys = await _runtime_event_scope_keys(
                provider,
                scope_key=scope,
                user=user,
                project_ids=tuple(project_ids),
            )
            # Use a cursor taken before the payload read.  A concurrent event
            # can cause one harmless replay/reload, but can never be skipped.
            event_sequence = await event_store.latest_event_sequence(
                scope_key=scope,
                scope_keys=event_scope_keys,
            )
            async def load_snapshot(on_chunk=None):
                with financial_generation_read_scope(enabled=bool(bundle_protocol) or view_key == "cost_summary"):
                    return await _runtime_materialized_snapshot(
                        app.state.runtime_snapshot_cache,
                        provider,
                        view_key=view_key,
                        scope_key=scope,
                        user=user,
                        event_sequence=event_sequence,
                        event_scope_keys=tuple(event_scope_keys),
                        cursor=cursor,
                        limit=limit,
                        source_keys=tuple(source_keys),
                        project_ids=tuple(project_ids),
                        presentation_contract_version=presentation_contract_version,
                        complete_flow=complete_flow,
                        flow_bundle=bool(bundle_protocol),
                        flow_chunk_sink=on_chunk,
                        flow_row_encoding=row_encoding,
                        flow_root=bool(root_protocol),
                        flow_bucket_rows=bool(row_protocol),
                        flow_row_hash_schema=row_protocol,
                        flow_content_repository=app.state.repository,
                        project_facts_schema=request.headers.get("X-CostFlow-Project-Facts", "project_facts.v1"),
                    )

            if bundle_protocol:
                from .runtime_snapshot_transfer import streaming_flow_bundle_response

                return await streaming_flow_bundle_response(load_snapshot)
            payload, content_hash, revision, generated_at = await load_snapshot()
        except (ReadModelUnavailable, InvalidReadModelCursor) as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": getattr(exc, "code", "runtime_snapshot_unavailable"), "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_runtime_snapshot", "message": str(exc)},
            ) from exc
        presentation = payload.get("presentation") if isinstance(payload, dict) else None
        metadata = presentation.get("metadata") if isinstance(presentation, dict) else None
        authoritative_footer = (
            dict(metadata.get("authoritative_footer") or {})
            if isinstance(metadata, dict)
            else {}
        )
        from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, published_snapshot_response

        encoded = PAYLOAD_GZIP_KEY in payload or bool(bundle_protocol)
        envelope = RuntimeSnapshotEnvelope(
            view_key=str(view_key),
            scope_key=scope,
            revision=revision,
            content_hash=content_hash,
            event_sequence=event_sequence,
            generated_at=generated_at,
            state=str(payload.get("state") or "incomplete"),
            presentation_contract_version=str(
                payload.get("presentation_contract_version") or ""
            ),
            missing_requirements=list(payload.get("missing_requirements") or ()),
            total_count=int(payload.get("total_count") or 0),
            full_content_hash=str(
                (payload.get("paging") or {}).get("full_content_hash") or ""
            ),
            logical_hash=str((payload.get("paging") or {}).get("logical_hash") or ""),
            next_cursor=str((payload.get("paging") or {}).get("next_cursor") or ""),
            authoritative_footer=authoritative_footer,
            payload=None if encoded else payload,
        )
        if profile_delta_base is not None and view_key in {"project_info", "cost_summary"} and not cursor:
            from .runtime_snapshot_transfer import published_profile_delta

            identity = (user.org_id, user.user_id, user.role, tuple(sorted(user.project_ids)),
                        view_key, scope, tuple(sorted(project_ids)), tuple(sorted(source_keys)),
                        limit, presentation_contract_version)
            delta = await published_profile_delta(app.state.runtime_snapshot_cache,
                identity=identity, snapshot=(payload, content_hash, revision, generated_at),
                base_hash=profile_delta_base)
            if delta is not None:
                return JSONResponse({**envelope.model_dump(mode="json", exclude={"payload"}),
                    "payload_delta": delta}, headers={"Cache-Control": "private, no-store"})
        if encoded:
            return published_snapshot_response(envelope, payload, accept_encoding=request.headers.get("accept-encoding", ""))
        return envelope

    @app.get("/events")
    async def change_event_stream(
        request: Request,
        scope_key: str = ORG_SCOPE_KEY,
        view_key: str = "",
        project_ids: list[str] = Query(default_factory=list),
        last_event_id: int = Query(default=0, ge=0),
        through_event_id: int | None = Query(default=None, ge=1),
        user: UserContext = Depends(_require_user),
    ) -> StreamingResponse:
        presentation_contract_version = _requested_presentation_contract_version(request)
        scope = _require_runtime_scope_access(scope_key, user)
        header_event_id = str(request.headers.get("last-event-id") or "").strip()
        try:
            cursor = int(header_event_id) if header_event_id else int(last_event_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_last_event_id",
                    "message": "Last-Event-ID must be numeric",
                },
            ) from exc
        if through_event_id is not None and not cursor < through_event_id <= cursor + 200:
            raise HTTPException(status_code=400, detail={"code": "invalid_event_replay_range"})
        store: ChangeEventStore = app.state.change_event_store
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            authorized_project_ids, _active_catalog, _catalog_complete = (
                await _runtime_requested_project_ids(
                    provider,
                    scope_key=scope,
                    user=user,
                    requested_project_ids=tuple(project_ids),
                )
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_runtime_scope", "message": str(exc)},
            ) from exc

        async def enrich_flow_event(item) -> dict[str, Any]:
            # The committed receipt already carries its exact FLOW successor.
            # Reading another complete generation here both amplifies an edit
            # and attaches metadata outside the receipt's content hash.
            if isinstance(item.authoritative.get("committed_delta"), dict):
                return {}
            if (item.operation == "source_flow_published"
                    and isinstance(item.authoritative.get("source_flow_delta"), dict)):
                return {}
            if str(item.entity_type or "") in {"source_metadata", "financial_ledger", "edit_history"}:
                return {}
            if str(item.entity_type or "") in {"source_rows", "compute_job"}:
                # These are invalidation/progress notifications, not legacy
                # single-row patches. Their consumer cannot use a full FLOW
                # enrichment; source publications carry their own successor.
                return {}
            if canonical_view_key(view_key) != "flow":
                return {}
            if presentation_contract_version != PRESENTATION_CONTRACT_VERSION:
                await await_flow_projection_warm(view_key)
            if not callable(getattr(provider, "complete_flow_projection_at_event", None)):
                raise ReadModelUnavailable("incremental FLOW reader is unavailable")
            try:
                native = await _runtime_complete_snapshot_payload(
                    provider,
                    view_key="flow",
                    scope_key=scope,
                    user=user,
                    limit=200,
                    project_ids=tuple(project_ids),
                    event_sequence=int(item.event_sequence),
                    presentation_contract_version=presentation_contract_version,
                )
            except (ReadModelPending, RuntimeTransferPending):
                # The durable change remains deliverable while its derived
                # snapshot is being published. Clients use the existing
                # manifest fallback; never attach an older financial snapshot.
                return {}
            return {
                "_snapshot_manifest": {
                    "view_key": "flow",
                    "revision": str(native.get("projection_revision") or ""),
                    "content_hash": str(item.content_hash or ""),
                    "event_sequence": int(item.event_sequence),
                    "state": str(native.get("state") or "incomplete"),
                    "presentation_contract_version": str(
                        native.get("presentation_contract_version") or ""
                    ),
                    "missing_requirements": list(
                        native.get("missing_requirements") or ()
                    ),
                    "total_count": int(native.get("total_count") or 0),
                    "full_content_hash": str(native.get("full_content_hash") or ""),
                    "logical_hash": str(native.get("logical_hash") or ""),
                    "next_cursor": str(native.get("next_cursor") or ""),
                    "authoritative_footer": dict(
                        native.get("authoritative_footer") or {}
                    ),
                }
            }

        async def check_stream_authority() -> bool:
            try:
                await _require_user(request, authorization=request.headers.get("Authorization", ""), actor_session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""))
            except HTTPException:
                return False
            return True

        return StreamingResponse(
            sse_event_stream(
                store,
                scope_key=scope,
                authorized_project_ids=(authorized_project_ids if scope == ORG_SCOPE_KEY else ()),
                after_event_id=cursor,
                through_event_id=through_event_id,
                event_enricher=enrich_flow_event if through_event_id is None else None,
                authorization_check=check_stream_authority if getattr(request.state, "lark_authenticated", False) else None,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                **({"X-CostFlow-Event-Replay": "range.v1"} if through_event_id is not None else {}),
                "Connection": "keep-alive",
            },
        )

    @app.post("/mutations/validate", response_model=MutationDryRunResponse)
    async def validate_mutation(
        body: MutationDryRunRequest,
        request: Request,
        user: UserContext = Depends(_require_user),
    ) -> MutationDryRunResponse:
        project_ids = list(_job_project_ids(body))
        _require_project_access(project_ids, user)
        repository: BusinessRepository = app.state.repository
        await _require_business_permission(
            repository,
            user,
            action=mutation_action(body.operation, body.entity_type),
            project_ids=project_ids,
        )
        active_graph: ImpactGraph = app.state.impact_graph
        impacted = active_graph.resolve_mutation(body)
        operation_id, diagnostics_id = _ids(request)
        return MutationDryRunResponse(
            accepted=impacted.operation != "*",
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            impacted=impacted,
            queued=bool(impacted.compute_jobs),
            reason="" if impacted.operation != "*" else "unknown impact rule",
        )

    @app.get("/mutations/recoverable", response_model=RecoverableMutationListResponse)
    async def list_recoverable_mutations(
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        user: UserContext = Depends(_require_user),
    ) -> RecoverableMutationListResponse:
        """Return only latest deletes the caller is currently allowed to restore."""

        repository: BusinessRepository = app.state.repository
        candidates = await repository.list_recoverable_mutations(limit=500, offset=0)
        from .postgres_mutations import MUTATION_HANDLERS

        allowed = []
        for item in candidates.items:
            if ("restore", item.entity_type) not in MUTATION_HANDLERS:
                continue
            probe = MutationDryRunRequest(
                operation="restore",
                entity_type=item.entity_type,
                entity_id=item.entity_id,
                expected_revision=item.expected_revision,
                payload=dict(item.payload),
                client_mutation_id="recoverable-list-probe",
            )
            project_ids = list(_job_project_ids(probe))
            try:
                _require_project_access(project_ids, user)
            except HTTPException:
                continue
            decision = await check_business_permission(
                repository,
                user,
                action=mutation_action("restore", item.entity_type),
                project_ids=project_ids,
            )
            if decision.allowed:
                allowed.append(item)
        page = allowed[offset : offset + limit + 1]
        return RecoverableMutationListResponse(
            items=page[:limit],
            limit=limit,
            offset=offset,
            has_more=len(page) > limit,
        )

    @app.post("/financial-ledgers/candidates")
    async def read_financial_ledger_candidates(
        body: dict[str, Any], user: UserContext = Depends(_require_user),
    ) -> dict[str, Any]:
        _require_project_access([str(body.get("project_id") or "").strip()], user)
        reader = getattr(app.state.repository, "read_financial_ledger_candidates", None)
        if not callable(reader):
            raise HTTPException(503, detail={"code": "ledger_candidates_unavailable"})
        try:
            return await reader(body, user=user)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(409, detail={"code": "ledger_projection_pending", "message": str(exc)}) from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, detail={"code": getattr(exc, "code", "invalid_ledger_request"), "message": str(exc)}) from exc

    @app.post("/financial-ledgers/read")
    async def read_published_financial_ledger(body: dict[str, Any], user: UserContext = Depends(_require_user)) -> dict[str, Any]:
        project_id = str(body.get("project_id") or "").strip()
        if not project_id:
            raise HTTPException(400, detail={"code": "ledger_project_required"})
        _require_project_access([project_id], user)
        for action in (mutation_action("upsert", "financial_ledger"), ACTION_EDIT_BUSINESS):
            await _require_business_permission(app.state.repository, user, action=action, project_ids=[project_id])
        reader = getattr(app.state.repository, "read_published_financial_ledger", None)
        if not callable(reader):
            raise HTTPException(503, detail={"code": "ledger_accounting_unavailable"})
        try:
            return await reader(project_id, user=user)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc

    @app.post("/financial-ledgers/preview")
    async def preview_financial_ledger(
        body: dict[str, Any], user: UserContext = Depends(_require_user),
    ) -> dict[str, Any]:
        project_ids = [str(body.get("project_id") or "").strip()]
        if not project_ids[0]:
            raise HTTPException(400, detail={"code": "ledger_project_required"})
        _require_project_access(project_ids, user)
        repository = app.state.repository
        for action in (mutation_action("upsert", "financial_ledger"), ACTION_EDIT_BUSINESS):
            await _require_business_permission(repository, user, action=action, project_ids=project_ids)
        preview = getattr(repository, "preview_financial_ledger", None)
        if not callable(preview):
            raise HTTPException(503, detail={"code": "ledger_accounting_unavailable"})
        try:
            return await preview(body, user=user)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message},
                                headers={"Retry-After": "1"} if exc.code == "ledger_accounting_busy" else None) from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, detail={"code": getattr(exc, "code", "invalid_ledger_request"), "message": str(exc)}) from exc

    @app.get("/edit-history")
    async def read_edit_history(user: UserContext = Depends(_require_user)) -> dict:
        read_history = getattr(app.state.repository, "edit_history", None)
        if not callable(read_history):
            raise HTTPException(503, detail={"code": "edit_history_unavailable",
                                            "message": "personal edit history is unavailable"})
        return await read_history(user=user)

    @app.post("/edit-history/move")
    async def move_edit_history(
        body: EditHistoryMoveRequest, request: Request,
        user: UserContext = Depends(_require_user),
    ) -> dict:
        session_id = request.headers.get("x-costflow-actor-session-id", "").strip()
        if not session_id:
            raise HTTPException(400, detail={"code": "actor_session_id_required",
                                            "message": "an active actor session is required"})
        body.actor_session_id = session_id
        move = getattr(app.state.repository, "move_edit_history", None)
        if not callable(move):
            raise HTTPException(503, detail={"code": "edit_history_unavailable",
                                            "message": "personal edit history is unavailable"})
        operation_id, diagnostics_id = _ids(request)
        try:
            return await move(body.model_dump(), user=user, operation_id=operation_id,
                              diagnostics_id=diagnostics_id)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        except RevisionConflict as exc:
            raise HTTPException(409, detail={"code": "edit_history_conflict",
                                            "message": "a selected record changed; nothing was restored"}) from exc

    @app.post("/mutations/receipt/compact")
    async def read_compact_mutation_receipt(
        body: CompactMutationReceiptRequest, user: UserContext = Depends(_require_user),
    ) -> dict:
        from .mutation_receipts import read_compact_mutation_receipt as read

        if not hasattr(app.state.repository, "_pool"):
            raise HTTPException(503, detail={"code": "mutation_receipt_unavailable"})
        try:
            return await read(app.state.repository, body, user=user)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc

    @app.post("/mutations/receipt")
    async def read_mutation_receipt(
        body: MutationReceiptRequest, user: UserContext = Depends(_require_user),
    ) -> dict:
        # This endpoint does not enter the mutation, permission-write, history,
        # event publication, or job queues. Same-user receipt identity survives
        # a new device/session; current project read scope still applies.
        for command in body.commands:
            _require_project_access(list(_job_project_ids(command)), user)
        read = getattr(app.state.repository, "mutation_receipt", None)
        if not callable(read):
            raise HTTPException(503, detail={"code": "mutation_receipt_unavailable"})
        try:
            return await read(body, user=user)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc

    @app.post("/mutations/batch")
    async def commit_mutation_batch(
        body: MutationBatchRequest, request: Request,
        idempotency_key: str = Header(default="", alias="Idempotency-Key"),
        actor_session_id: str = Header(default="", alias="X-CostFlow-Actor-Session-Id"),
        user: UserContext = Depends(_require_user),
    ) -> dict:
        if not actor_session_id or idempotency_key != body.idempotency_key:
            raise HTTPException(400, detail={"code": "batch_identity_required",
                                            "message": "the active session and exact batch identity are required"})
        for command in body.commands:
            command.actor_session_id = actor_session_id
            _apply_mutation_write_contract(command, idempotency_key=command.idempotency_key,
                                           actor_session_id=actor_session_id)
            _require_project_access(list(_job_project_ids(command)), user)
        commit = getattr(app.state.repository, "commit_mutation_batch", None)
        if not callable(commit):
            raise HTTPException(503, detail={"code": "atomic_batch_unavailable"})
        operation_id, diagnostics_id = _ids(request)
        try:
            return await commit(body, user=user, operation_id=operation_id, diagnostics_id=diagnostics_id)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        except RevisionConflict as exc:
            raise HTTPException(409, detail={"code": "batch_revision_conflict",
                                            "message": "a selected row changed; no edits were saved",
                                            "entity_key": exc.entity_key}) from exc
        except (UnknownImpact, ValueError) as exc:
            raise HTTPException(400, detail={"code": "invalid_batch_edit",
                                            "message": "a selected edit is invalid; no edits were saved"}) from exc

    @app.post("/financial-ledgers/commit", response_model=MutationCommitResponse)
    @app.post("/mutations", response_model=MutationCommitResponse)
    async def commit_mutation(
        body: MutationDryRunRequest,
        request: Request,
        idempotency_key: str = Header(default="", alias="Idempotency-Key"),
        actor_session_id: str = Header(default="", alias="X-CostFlow-Actor-Session-Id"),
        user: UserContext = Depends(_require_user),
    ) -> MutationCommitResponse:
        if request.url.path == "/financial-ledgers/commit" and (body.entity_type, body.operation) != ("financial_ledger", "upsert"):
            raise HTTPException(400, detail={"code": "invalid_ledger_request",
                                            "message": "this endpoint only accepts ledger accounting"})
        _apply_mutation_write_contract(
            body,
            idempotency_key=idempotency_key,
            actor_session_id=actor_session_id,
        )
        project_ids = list(_job_project_ids(body))
        _require_project_access(project_ids, user)
        active_graph: ImpactGraph = app.state.impact_graph
        repository: BusinessRepository = app.state.repository
        await _require_business_permission(
            repository,
            user,
            action=mutation_action(body.operation, body.entity_type),
            project_ids=project_ids,
        )
        if body.entity_type == "financial_ledger":
            await _require_business_permission(
                repository, user, action=ACTION_EDIT_BUSINESS, project_ids=project_ids,
            )
        impacted = active_graph.resolve_mutation(body)
        operation_id, diagnostics_id = _ids(request)
        try:
            return await repository.commit_mutation(
                body,
                user=user,
                impact=impacted,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
            )
        except UnknownImpact as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "unknown_impact_rule",
                    "message": "mutation has no approved impact rule",
                },
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": getattr(exc, "code", "invalid_mutation_request"),
                    "message": str(exc),
                },
            ) from exc
        except RevisionConflict as exc:
            if exc.entity_key:
                expected_revision = (
                    exc.expected_revision
                    if exc.expected_revision is not None
                    else (
                        body.expected_revision
                        if body.expected_revision is not None
                        else body.base_revision
                    )
                )
                message = (
                    f"base_revision {expected_revision} for {exc.entity_key} is stale; "
                    f"current revision is {exc.current_revision}"
                )
            else:
                message = (
                    f"base_revision {body.base_revision} is stale; "
                    f"current revision is {exc.current_revision}"
                )
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "revision_conflict",
                    "message": message,
                    "entity_key": exc.entity_key,
                    "current_revision": exc.current_revision,
                    "current_value": exc.current_value,
                    "modified_by": exc.current_actor,
                    "modified_at": exc.current_modified_at,
                },
            ) from exc
        except MutationRejected as exc:
            raise HTTPException(
                status_code=exc.status_code,
                headers={"Retry-After": "1"} if exc.code == "ledger_accounting_busy" else None,
                detail={
                    "code": exc.code,
                    "message": exc.message,
                },
            ) from exc

    @app.post("/diagnostics/client-errors", response_model=ClientDiagnosticResponse)
    async def client_diagnostic(
        body: ClientDiagnosticRequest,
        request: Request,
        user: UserContext = Depends(_require_user),
    ) -> ClientDiagnosticResponse:
        repository: BusinessRepository = app.state.repository
        operation_id, diagnostics_id = _ids(request)
        return await repository.record_client_diagnostic(
            body,
            user=user,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )

    @app.get("/diagnostics/client-events", response_model=ClientDiagnosticListResponse)
    async def list_client_diagnostics(
        user_id: str = Query(default=""),
        component: str = Query(default=""),
        severity: str = Query(default=""),
        machine_id: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        user: UserContext = Depends(_require_user),
    ) -> ClientDiagnosticListResponse:
        _require_admin_access(user, feature="client diagnostics")
        repository: BusinessRepository = app.state.repository
        return await repository.list_client_diagnostics(
            user_id=user_id,
            component=component,
            severity=severity,
            machine_id=machine_id,
            limit=limit,
            offset=offset,
        )

    @app.get("/read-models/projects", response_model=ReadModelEnvelope)
    async def read_projects(user: UserContext = Depends(_require_user)) -> ReadModelEnvelope:
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            return build_read_model_envelope(
                "project_master",
                payload=_scope_project_payload(
                    await run_in_threadpool(provider.project_master), user
                ),
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/vendors", response_model=ReadModelEnvelope)
    async def read_vendors(user: UserContext = Depends(_require_user)) -> ReadModelEnvelope:
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            return build_read_model_envelope(
                "vendor_master",
                payload=await run_in_threadpool(provider.vendor_master),
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/permissions/self", response_model=ReadModelEnvelope)
    async def read_self_permissions(
        project_uid: str = "",
        user: UserContext = Depends(_require_user),
    ) -> ReadModelEnvelope:
        provider: ReadModelProvider = app.state.read_model_provider
        repository: BusinessRepository = app.state.repository
        try:
            payload = await run_in_threadpool(
                lambda: provider.permission_self(user=user, project_uid=project_uid)
            )
            payload = dict(payload)
            project_scope = [str(project_uid).strip()] if str(project_uid).strip() else []
            actions: dict[str, dict[str, Any]] = {}
            for action in sorted(RULE_OVERRIDABLE_ACTIONS):
                decision = await check_business_permission(
                    repository,
                    user,
                    action=action,
                    project_ids=project_scope,
                )
                actions[action] = {
                    "allowed": bool(decision.allowed),
                    "reason": str(decision.reason or ""),
                }
            actions["edit_business"] = dict(actions[ACTION_EDIT_BUSINESS])
            payload["actions"] = actions
            return build_read_model_envelope(
                "permission_self",
                scope={"project_uid": project_uid},
                payload=payload,
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/project-info", response_model=ReadModelEnvelope)
    async def read_project_info(user: UserContext = Depends(_require_user)) -> ReadModelEnvelope:
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            return build_read_model_envelope(
                "project_info",
                payload=await run_in_threadpool(provider.project_info),
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/cost-summary", response_model=ReadModelEnvelope)
    async def read_cost_summary(
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
        project_types: list[str] = Query(default_factory=list),
        cost_owners: list[str] = Query(default_factory=list),
        include_unconfirmed: bool = True,
        cached_only: bool = False,
    ) -> ReadModelEnvelope:
        provider: ReadModelProvider = app.state.read_model_provider
        scope = {
            "project_ids": list(project_ids),
            "project_types": list(project_types),
            "cost_owners": list(cost_owners),
            "include_unconfirmed": include_unconfirmed,
            "cached_only": cached_only,
        }
        try:
            payload = await run_in_threadpool(
                lambda: provider.cost_summary(
                    user=user,
                    project_ids=tuple(project_ids),
                    project_types=tuple(project_types),
                    cost_owners=tuple(cost_owners),
                    include_unconfirmed=include_unconfirmed,
                    cached_only=cached_only,
                )
            )
            return build_read_model_envelope(
                "cost_summary",
                scope=scope,
                payload=payload,
                snapshot_version=str(payload.get("projection_revision") or "").strip(),
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/off-process-costs", response_model=ReadModelEnvelope)
    async def read_off_process_costs(
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
    ) -> ReadModelEnvelope:
        provider: ReadModelProvider = app.state.read_model_provider
        effective = _read_model_project_scope(project_ids, user)
        try:
            payload = await run_in_threadpool(provider.off_process_costs)
            if project_ids:
                allowed = set(effective)
                payload = dict(payload)
                payload["rows"] = [
                    row
                    for row in payload.get("rows", [])
                    if str(row.get("project_id") or "").strip() in allowed
                ]
            return build_read_model_envelope(
                "off_process_costs",
                scope={"project_ids": list(effective)},
                payload=payload,
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/cost-code-dict", response_model=ReadModelEnvelope)
    async def read_cost_code_dict(
        response: Response,
        user: UserContext = Depends(_require_user),
        limit: int = Query(default=200, ge=1, le=250),
        cursor: str = Query(default=""),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        del user
        provider: ReadModelProvider = app.state.read_model_provider
        scope = {"limit": limit, "cursor": str(cursor or "")}
        try:
            payload = await run_in_threadpool(
                lambda: provider.cost_code_dict(limit=limit, cursor=cursor)
            )
            return _a8_read_model_response(
                response=response,
                read_model="cost_code_dict",
                scope=scope,
                payload=payload,
                if_none_match=if_none_match,
            )
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_cursor", "message": str(exc)},
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/worker-roster", response_model=ReadModelEnvelope)
    async def read_retired_view(user: UserContext = Depends(_require_user)) -> ReadModelEnvelope:
        raise HTTPException(status_code=410, detail={"code": "feature_retired",
            "message": "Worker roster has been merged into Suppliers. Update the desktop client."})

    @app.get("/read-models/source-transactions", response_model=ReadModelEnvelope)
    async def read_source_transactions(
        user: UserContext = Depends(_require_user),
        source_keys: list[str] = Query(default_factory=list),
        limit: int = Query(default=500, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
        cursor: str = Query(default=""),
    ) -> ReadModelEnvelope:
        if offset:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_cursor",
                    "message": (
                        "source transactions uses revision-bound keyset cursors; "
                        "offset pagination is retired"
                    ),
                },
            )
        provider: ReadModelProvider = app.state.read_model_provider
        clean_source_keys = tuple(
            str(item or "").strip() for item in source_keys if str(item or "").strip()
        )
        scope = {
            "source_keys": list(clean_source_keys),
            "limit": limit,
        }
        if str(cursor or "").strip():
            scope["cursor"] = str(cursor).strip()
        try:
            payload = _scope_project_payload(
                await run_in_threadpool(
                    lambda: provider.source_transactions(
                        source_keys=clean_source_keys,
                        limit=limit,
                        offset=offset,
                        cursor=cursor,
                    )
                ),
                user,
            )
            envelope = build_read_model_envelope(
                "source_transactions",
                scope=scope,
                payload=payload,
            )
            projection_revision = str(payload.get("projection_revision") or "").strip()
            if projection_revision:
                envelope.snapshot_version = projection_revision
            return envelope
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_cursor", "message": str(exc)},
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.post("/read-models/project-mappings/batch", response_model=ReadModelEnvelope)
    async def read_project_mappings(
        request: ProjectMappingsBatchRequest,
        response: Response,
        user: UserContext = Depends(_require_user),
    ) -> ReadModelEnvelope | Response:
        del user
        tokens = tuple(str(token or "").strip() for token in request.source_project_tokens)
        if (
            any(not token or ":" in token for token in tokens)
            or len(set(tokens)) != len(tokens)
            or len({token.casefold() for token in tokens}) != len(tokens)
        ):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_project_mapping_tokens",
                    "message": "mapping token scope is invalid or duplicated",
                },
            )
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            payload = await run_in_threadpool(
                lambda: provider.project_mappings(source_project_tokens=tokens)
            )
            return _a8_read_model_response(
                response=response,
                read_model="project_mappings",
                scope={"source_project_tokens": list(tokens)},
                payload=payload,
                if_none_match="",
            )
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get(
        "/read-models/project-mappings/{source_project_token}", response_model=ReadModelEnvelope
    )
    async def read_project_mapping(
        source_project_token: str,
        response: Response,
        user: UserContext = Depends(_require_user),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        token = str(source_project_token or "").strip()
        if not token or ":" in token:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "invalid_project_mapping_token",
                    "message": "mapping token is invalid",
                },
            )
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            payload = await run_in_threadpool(
                lambda: provider.project_mapping(source_project_token=token)
            )
            mapping = payload.get("mapping") or {}
            if (
                not isinstance(mapping, dict)
                or str(mapping.get("source_project_token") or "").strip() != token
            ):
                raise ReadModelUnavailable(
                    "project mapping identity is unavailable for the requested token"
                )
            envelope = build_read_model_envelope(
                "project_mapping",
                scope={"source_project_token": token},
                payload=payload,
                generated_at=str(mapping.get("updated_at") or ""),
            )
            etag = f'"{envelope.snapshot_version}"'
            if _etag_matches(if_none_match, etag):
                return Response(status_code=304, headers={"ETag": etag})
            response.headers["ETag"] = etag
            response.headers["X-Project-Mapping-Revision"] = str(mapping.get("revision") or "")
            return envelope
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/flow-projection", response_model=ReadModelEnvelope)
    async def read_flow_projection(
        response: Response,
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
        limit: int = Query(default=200, ge=1, le=500),
        cursor: str = Query(default=""),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        requested = tuple(
            sorted(
                {
                    str(project_id or "").strip()
                    for project_id in project_ids
                    if str(project_id or "").strip()
                }
            )
        )
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            effective = requested
            scope = {
                "project_ids": list(effective),
                "limit": limit,
                "cursor": str(cursor or ""),
            }
            payload = await run_in_threadpool(
                lambda: provider.flow_projection(
                    project_ids=effective,
                    limit=limit,
                    cursor=cursor,
                )
            )
            return _a8_read_model_response(
                response=response,
                read_model="flow_projection",
                scope=scope,
                payload=payload,
                if_none_match=if_none_match,
            )
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_cursor", "message": str(exc)},
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/read-models/project-budgets/{project_id}", response_model=ReadModelEnvelope)
    async def read_project_budget(
        project_id: str,
        response: Response,
        user: UserContext = Depends(_require_user),
        limit: int = Query(default=100, ge=1, le=250),
        cursor: str = Query(default=""),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        clean_project_id = str(project_id or "").strip()
        if not clean_project_id:
            raise HTTPException(status_code=400, detail={"code": "invalid_project_id"})
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            payload = await run_in_threadpool(
                lambda: provider.project_budget(
                    project_id=clean_project_id, limit=limit, cursor=cursor
                )
            )
            return _a8_read_model_response(
                response=response,
                read_model="project_budget",
                scope={"project_id": clean_project_id, "limit": limit, "cursor": str(cursor or "")},
                payload=payload,
                if_none_match=if_none_match,
            )
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400, detail={"code": "invalid_cursor", "message": str(exc)}
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503, detail={"code": "read_model_unavailable", "message": str(exc)}
            ) from exc

    @app.get("/read-models/contract-ledger", response_model=ReadModelEnvelope)
    async def read_contract_ledger(
        response: Response,
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
        limit: int = Query(default=200, ge=1, le=250),
        cursor: str = Query(default=""),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            effective = _read_model_project_scope(
                project_ids,
                user,
            )
            payload = await run_in_threadpool(
                lambda: provider.contract_ledger(project_ids=effective, limit=limit, cursor=cursor)
            )
            return _a8_read_model_response(
                response=response,
                read_model="contract_ledger",
                scope={"project_ids": list(effective), "limit": limit, "cursor": str(cursor or "")},
                payload=payload,
                if_none_match=if_none_match,
            )
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400, detail={"code": "invalid_cursor", "message": str(exc)}
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503, detail={"code": "read_model_unavailable", "message": str(exc)}
            ) from exc

    @app.get("/read-models/cost-report", response_model=ReadModelEnvelope)
    async def read_cost_report(
        response: Response,
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
        limit: int = Query(default=100, ge=1, le=250),
        cursor: str = Query(default=""),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        provider: ReadModelProvider = app.state.read_model_provider
        try:
            effective = _read_model_project_scope(
                project_ids,
                user,
            ) or await _runtime_project_ids(
                provider,
                scope_key=ORG_SCOPE_KEY,
                user=user,
            )
            payload = await run_in_threadpool(
                lambda: provider.cost_report(project_ids=effective, limit=limit, cursor=cursor)
            )
            return _a8_read_model_response(
                response=response,
                read_model="cost_report",
                scope={"project_ids": list(effective), "limit": limit, "cursor": str(cursor or "")},
                payload=payload,
                if_none_match=if_none_match,
            )
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400, detail={"code": "invalid_cursor", "message": str(exc)}
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503, detail={"code": "read_model_unavailable", "message": str(exc)}
            ) from exc

    @app.get("/read-models/analysis/{view_key}", response_model=ReadModelEnvelope)
    async def read_analysis_projection(
        view_key: str,
        response: Response,
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
        limit: int = Query(default=100, ge=1, le=250),
        cursor: str = Query(default=""),
        granularity: str = Query(default="month"),
        record_keys: list[str] = Query(default_factory=list),
        if_none_match: str = Header(default="", alias="If-None-Match"),
    ) -> ReadModelEnvelope | Response:
        if view_key not in ANALYSIS_VIEW_KEYS:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "unknown_analysis_projection",
                    "message": f"unknown analysis projection {view_key!r}",
                },
            )
        requested = tuple(
            sorted(
                {
                    str(project_id or "").strip()
                    for project_id in project_ids
                    if str(project_id or "").strip()
                }
            )
        )
        provider: ReadModelProvider = app.state.read_model_provider
        clean_record_keys = tuple(
            sorted({str(key or "").strip() for key in record_keys if str(key or "").strip()})
        )
        if len(clean_record_keys) > 250:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_record_keys", "message": "record_keys exceeds 250"},
            )
        try:
            effective = requested or await _runtime_project_ids(
                provider,
                scope_key=ORG_SCOPE_KEY,
                user=user,
            )
            scope = {
                "view_key": view_key,
                "project_ids": list(effective),
                "limit": limit,
                "cursor": str(cursor or ""),
                "granularity": granularity if view_key == "payment" else "",
                "record_keys": list(clean_record_keys) if view_key == "payment" else [],
            }
            payload = await run_in_threadpool(
                lambda: provider.analysis_projection(
                    view_key=view_key,
                    project_ids=effective,
                    limit=limit,
                    cursor=cursor,
                    granularity=granularity,
                    record_keys=clean_record_keys,
                )
            )
            return _a8_read_model_response(
                response=response,
                read_model="analysis_projection",
                scope=scope,
                payload=payload,
                if_none_match=if_none_match,
            )
        except InvalidReadModelCursor as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_cursor", "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail={"code": "invalid_payment_filter", "message": str(exc)}
            ) from exc
        except ReadModelUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "read_model_unavailable", "message": str(exc)},
            ) from exc

    @app.get("/compute/queue/status", response_model=QueueStatus)
    async def queue_status(_: UserContext = Depends(_require_user)) -> QueueStatus:
        repository: BusinessRepository = app.state.repository
        return QueueStatus(
            counts=await repository.queue_counts(),
            max_worker_count=settings.max_worker_count,
            max_inline_compute_ms=settings.max_inline_compute_ms,
            default_queue_timeout_seconds=settings.default_queue_timeout_seconds,
        )

    @app.get("/jobs", response_model=ComputeJobListResponse)
    async def list_compute_jobs(
        user: UserContext = Depends(_require_user),
        project_ids: list[str] = Query(default_factory=list),
        status: str = "",
        job_type: str = "",
        source_key: str = "",
        source_batch_id: str = "",
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> ComputeJobListResponse:
        _require_project_access(project_ids, user)
        repository: BusinessRepository = app.state.repository
        return await repository.list_compute_jobs(
            user=user,
            project_ids=tuple(project_ids),
            status=status,
            job_type=job_type,
            source_key=source_key,
            source_batch_id=source_batch_id,
            limit=limit,
            offset=offset,
        )

    @app.post("/jobs", response_model=ComputeJobResponse)
    async def start_compute_job(
        body: ComputeJobStartRequest,
        request: Request,
        user: UserContext = Depends(_require_user),
    ) -> ComputeJobResponse:
        if body.split_compensation is not None:
            from .postgres_repository import PostgresBusinessRepository

            if (user.org_id != ORG_ID or user.role not in {"admin", "super_admin"}
                    or not user.user_id or user.user_id == "local" or user.force_password_change):
                raise HTTPException(403, detail={"code": "split_compensation_denied",
                    "message": "authenticated organization administrator required"})
            session_id = request.headers.get("X-CostFlow-Actor-Session-Id", "").strip()
            if not session_id:
                raise HTTPException(401, detail={"code": "actor_session_id_required",
                    "message": "split compensation requires an active actor session"})
            await require_secure_import_session(user, session_id)
            if not isinstance(app.state.repository, PostgresBusinessRepository):
                raise HTTPException(503, detail={"code": "split_compensation_storage_required",
                    "message": "split compensation requires PostgreSQL evidence"})
        requested_account_id = str(body.scope.get("account_id") or "").strip()
        if requested_account_id and requested_account_id != user.user_id:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "account_scope_denied",
                    "message": "job account scope does not match the authenticated user",
                },
            )
        if str(body.job_type or "").strip() != APPLY_AI_COST_ANALYSIS_JOB_TYPE:
            _require_project_access(list(body.resolved_project_ids()), user)
        repository: BusinessRepository = app.state.repository
        operation_id, diagnostics_id = _ids(request)
        try:
            return await repository.queue_compute_job(
                body,
                user=user,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
            )
        except MutationRejected as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

    @app.post("/jobs/run-once", response_model=ComputeJobRunResponse)
    async def run_compute_jobs_once(
        user: UserContext = Depends(_require_user),
        max_jobs: int = Query(default=50, ge=1, le=200),
        job_ids: list[str] | None = Query(default=None),
        wait_ms: int = Query(default=0, ge=0, le=30_000),
    ) -> ComputeJobRunResponse:
        _require_admin_access(user, feature="compute job runner")
        clean_job_ids = tuple(str(job_id or "").strip() for job_id in (job_ids or ()))
        if clean_job_ids and (
            any(not job_id for job_id in clean_job_ids)
            or len(set(clean_job_ids)) != len(clean_job_ids)
            or len(clean_job_ids) > max_jobs
        ):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "compute_job_target_set_invalid",
                    "message": ("job_ids must be unique, non-empty and within max_jobs"),
                },
            )
        repository: BusinessRepository = app.state.repository
        deadline = time.monotonic() + (wait_ms / 1000)
        while True:
            result = await repository.run_queued_compute_jobs(
                max_jobs=max_jobs,
                target_job_ids=clean_job_ids,
            )
            if result.attempted or wait_ms == 0:
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result
            await asyncio.sleep(min(0.1, remaining))

    @app.get("/jobs/{job_id}", response_model=ComputeJobResponse)
    async def read_compute_job(
        job_id: str,
        user: UserContext = Depends(_require_user),
    ) -> ComputeJobResponse:
        repository: BusinessRepository = app.state.repository
        try:
            return await repository.get_compute_job(job_id, user=user)
        except ComputeJobNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "compute_job_not_found", "message": str(exc)},
            ) from exc

    @app.post("/jobs/{job_id}/cancel", response_model=ComputeJobResponse)
    async def cancel_compute_job(
        job_id: str,
        user: UserContext = Depends(_require_user),
    ) -> ComputeJobResponse:
        repository: BusinessRepository = app.state.repository
        try:
            return await repository.cancel_compute_job(job_id, user=user)
        except ComputeJobNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "compute_job_not_found", "message": str(exc)},
            ) from exc
        except MutationRejected as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

    def bind_manual_lark_intent(body, request):
        # A header is ignored by old servers: manual compatibility does not
        # depend on sending new fields to their extra=forbid inventory model.
        intent = request.headers.get("X-CostFlow-Lark-Import-Intent", "")
        if intent and (intent != "manual_file" or body.capture is not None
                       or body.source_key not in {"speed_lark", "payment_lark"}):
            raise HTTPException(400, detail={"code": "invalid_lark_import_intent"})
        update = {"lark_import_intent": intent or None}
        if hasattr(body, "inventory"):
            update["inventory"] = body.inventory.model_copy(update=update)
        return body.model_copy(update=update)

    @app.post("/source/inventory", response_model=SourceInventoryResponse)
    async def compare_source_inventory(
        body: SourceInventoryRequest, request: Request, user: UserContext = Depends(_require_user),
    ) -> SourceInventoryResponse:
        repository = app.state.repository
        await _require_business_permission(repository, user, action=ACTION_IMPORT_SOURCE_DATA, project_ids=[])
        body = bind_manual_lark_intent(body, request)
        compare = getattr(repository, "compare_source_inventory", None)
        if not callable(compare):
            raise HTTPException(status_code=501, detail={"code": "source_delta_unavailable"})
        try:
            if body.capture is not None:
                store = app.state.source_refresh
                if store is None:
                    raise HTTPException(409, detail={"code": "source_refresh_unavailable"})
                return await compare(body, user=user, actor_session_id=request.headers.get(
                    "X-CostFlow-Actor-Session-Id", ""))
            return await compare(body, user=user)
        except RefreshRejected as exc:
            raise HTTPException(409, detail={"code": exc.code}) from exc
        except RevisionConflict as exc:
            raise HTTPException(status_code=409, detail={"code": "revision_conflict",
                "current_revision": exc.current_revision}) from exc

    @app.post("/source/delta/result", response_model=SourceImportResponse)
    async def read_source_delta_result(
        body: SourceDeltaResultRequest, user: UserContext = Depends(_require_user),
    ) -> SourceImportResponse:
        repository = app.state.repository
        await _require_business_permission(repository, user, action=ACTION_IMPORT_SOURCE_DATA, project_ids=[])
        read = getattr(repository, "source_delta_result", None)
        if not callable(read):
            raise HTTPException(501, detail={"code": "source_delta_unavailable"})
        result = await read(body, user=user)
        if result is None:
            raise HTTPException(404, detail={"code": "source_delta_not_found"})
        return result

    @app.post("/source/delta", response_model=SourceImportResponse | SourceDeltaPreviewResponse)
    async def commit_source_delta(
        body: SourceDeltaCommitRequest | SourceDeltaCompressedRequest, request: Request,
        preview: bool = False,
        user: UserContext = Depends(_require_user),
    ) -> SourceImportResponse | SourceDeltaPreviewResponse:
        repository = app.state.repository
        await _require_business_permission(repository, user, action=ACTION_IMPORT_SOURCE_DATA, project_ids=[])
        if isinstance(body, SourceDeltaCompressedRequest):
            from costflow.services.source_delta_wire import (
                SourceDeltaSizeError,
                decode_source_delta,
            )

            try:
                # Authorization precedes expansion. The resulting model follows
                # exactly the same session/version/hash/atomic commit path.
                body = SourceDeltaCommitRequest.model_validate_json(decode_source_delta(body.payload))
            except SourceDeltaSizeError as exc:
                raise HTTPException(413, detail={"code": "request_body_too_large",
                    "message": str(exc)}) from exc
            except ValueError as exc:
                raise HTTPException(400, detail={"code": "invalid_source_delta",
                    "message": "invalid compressed source delta"}) from exc
        body = bind_manual_lark_intent(body, request)
        # Old servers reject this unknown body field instead of accidentally
        # committing a preview if a rollback occurs after capability discovery.
        if preview != body.preview_only:
            raise HTTPException(400, detail={"code": "source_preview_mode_mismatch"})
        session_id = request.headers.get("X-CostFlow-Actor-Session-Id", "").strip()
        if not session_id or (body.actor_session_id and body.actor_session_id != session_id):
            raise HTTPException(400, detail={"code": "actor_session_id_mismatch"})
        _apply_source_import_write_contract(body, actor_session_id=session_id,
            idempotency_key=request.headers.get("Idempotency-Key", ""))
        commit = getattr(repository, "commit_source_delta", None)
        if not callable(commit):
            raise HTTPException(501, detail={"code": "source_delta_unavailable"})
        operation_id, diagnostics_id = _ids(request)
        try:
            if preview:
                preview_source = getattr(repository, "preview_source_delta", None)
                if not callable(preview_source):
                    raise HTTPException(501, detail={"code": "source_preview_unavailable"})
                return await preview_source(body, user=user)
            return await commit(body, user=user, impact=app.state.impact_graph.resolve("import", "source_rows"),
                operation_id=operation_id, diagnostics_id=diagnostics_id)
        except RevisionConflict as exc:
            raise HTTPException(409, detail={"code": "revision_conflict", "current_revision": exc.current_revision}) from exc
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
        except RefreshRejected as exc:
            raise HTTPException(409, detail={"code": exc.code}) from exc
        except ValueError as exc:
            raise HTTPException(400, detail={"code": "invalid_source_delta", "message": str(exc)}) from exc

    @app.get("/source/revisions", response_model=SourceRevisionResponse)
    async def read_source_revision(
        source_kind: str,
        source_key: str,
        user: UserContext = Depends(_require_user),
    ) -> SourceRevisionResponse:
        repository: BusinessRepository = app.state.repository
        await _require_business_permission(
            repository,
            user,
            action=ACTION_IMPORT_SOURCE_DATA,
            project_ids=[],
        )
        clean_source_kind = str(source_kind or "").strip()
        if clean_source_kind not in {"source_rows", "file_import"}:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "unknown_source_kind",
                    "message": "source_kind must be source_rows or file_import",
                },
            )
        clean_source_key = str(source_key or "").strip()
        if not clean_source_key:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "source_key_required",
                    "message": "source_key is required",
                },
            )
        revision = await repository.source_revision(
            source_kind=clean_source_kind,
            source_key=clean_source_key,
        )
        return SourceRevisionResponse(
            source_kind=clean_source_kind,
            source_key=clean_source_key,
            revision=revision,
        )

    async def resolve_secure_import_user(request: Request) -> UserContext:
        return await _require_user(
            request,
            authorization=request.headers.get("Authorization", ""),
            actor_session_id=request.headers.get("X-CostFlow-Actor-Session-Id", ""),
        )

    async def source_refresh_authority(request):
        user = await resolve_secure_import_user(request)
        await _require_business_permission(app.state.repository, user,
                                          action=ACTION_IMPORT_SOURCE_DATA, project_ids=[])
        store = app.state.source_refresh
        if store is None or not await store.available():
            raise HTTPException(503, detail={"code": "source_refresh_unavailable"})
        session = request.headers.get("X-CostFlow-Actor-Session-Id", "").strip()
        if not session:
            raise HTTPException(401, detail={"code": "actor_session_required"})
        return store, user, session

    from .source_contract_recovery_router import create_source_contract_recovery_router
    app.include_router(create_source_contract_recovery_router(resolve_user=resolve_secure_import_user))

    from .source_refresh_router import create_source_refresh_router

    @app.get("/contracts/{contract_id}/proposals/resolve")
    async def resolve_proposal_links(contract_id: str, request: Request):
        from .contract_proposals import load_contract_proposal_binding, resolve_contract_proposals
        user = await resolve_secure_import_user(request)
        try:
            head, projects = await load_contract_proposal_binding(
                app.state.repository, org_id=user.org_id, contract_id=contract_id)
            if not projects and user.role not in {"admin", "super_admin"}:
                raise HTTPException(403, detail={"code": "project_access_denied"})
            _require_project_access(projects, user)
            result = await resolve_contract_proposals(head)
            current = await resolve_secure_import_user(request)
            if (current.org_id, current.user_id) != (user.org_id, user.user_id):
                raise HTTPException(401, detail={"code": "account_changed"})
            _require_project_access(projects, current)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except ValueError as exc:
            code = str(exc)
            if not code.replace("_", "").isalnum():
                code = "contract_proposal_resolution_failed"
            raise HTTPException(409, detail={"code": code[:100]}) from None

    async def original_form_handler(body, request, user, session):
        from .original_form_refresh import refresh_original_forms
        operation_id, diagnostics_id = _ids(request)
        async def before_commit():
            _store, current_user, current_session = await source_refresh_authority(request)
            if (current_user.org_id, current_user.user_id, current_session) != (user.org_id, user.user_id, session):
                raise HTTPException(401, detail={"code": "account_changed"})
        return await refresh_original_forms(app.state.repository, user=user,
            session_id=session, source_key=body.source_key, record_keys=body.record_keys,
            capture_id=body.capture_id,
            begin_key=body.begin_key, impact=app.state.impact_graph.resolve("import", "source_rows"),
            operation_id=operation_id, diagnostics_id=diagnostics_id, before_commit=before_commit)

    async def native_approval_handler(user, session, body, check_actor):
        if body.archived_instance_codes:
            from .native_approval_instances import reproject_archived_page

            return await reproject_archived_page(app.state.repository, user, session, body, check_actor)
        from .native_approval_schedule import process_window_page
        return await process_window_page(app.state.repository, user, session, body, check_actor)

    async def read_native_approval(user, code):
        from .lark_provider import LarkSettings
        settings = LarkSettings.from_env()
        if settings.org_id != user.org_id:
            return None
        async with app.state.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select instance from business_native_approval_instances "
                                  "where org_id=%s and tenant_key=%s and instance_code=%s",
                                  (user.org_id, settings.tenant_key, code))
                row = await cur.fetchone()
                return row["instance"] if row else None

    app.include_router(create_source_refresh_router(source_refresh_authority, original_form_handler,
                                                   native_approval_handler, read_native_approval))

    async def require_secure_import_session(user: UserContext, session_id: str) -> None:
        checker: SessionChecker = app.state.session_checker
        try:
            await checker.require_active(user=user, session_id=session_id)
        except SessionCheckError as exc:
            raise HTTPException(
                status_code=401, detail={"code": exc.code, "message": exc.message}
            ) from exc

    async def apply_secure_file_import(parsed, run, idempotency_key: str, *, user: UserContext) -> dict[str, Any]:
        repository: BusinessRepository = app.state.repository
        active_graph: ImpactGraph = app.state.impact_graph
        request = run.request
        if (user.user_id != run.user_id or user.org_id != request.org_id
                or request.org_id != ORG_ID):
            raise ImportAuthorizationError("import confirmation owner or organization differs")
        if parsed.source_kind == "source_rows":
            body = SourceImportRequest(
                source_kind=parsed.source_kind,
                source_key=parsed.source_key,
                base_revision=request.base_revision,
                client_import_id=idempotency_key,
                source_detail=parsed.source_detail,
                source_columns=parsed.source_columns,
                matched_columns=parsed.matched_columns,
                rows=parsed.rows,
                rows_skipped=parsed.rows_skipped,
                import_mode=request.import_mode,
                form_key=request.form_key,
                snapshot_mode=request.snapshot_mode,
                identity_version=request.identity_version,
                file_sha256=run.file_hash,
                reconciliation_plan_hash=run.reconciliation_plan_hash,
                ramp_resolutions=list(run.ramp_resolutions),
            )
            _apply_source_import_write_contract(
                body,
                idempotency_key=idempotency_key,
                actor_session_id=request.actor_session_id,
            )
            try:
                response = await repository.import_source(
                    body,
                    user=user,
                    impact=active_graph.resolve("import", body.source_kind),
                    operation_id=request.operation_id,
                    diagnostics_id=request.diagnostics_id,
                )
            except RevisionConflict as exc:
                raise ImportConflictError(
                    f"base_revision {request.base_revision} is stale; current revision is {exc.current_revision}"
                ) from exc
            return response.model_dump()

        impacted = active_graph.resolve("import", parsed.entity_type)
        if impacted.operation == "*":
            raise ValueError(f"file import has no approved impact rule: {parsed.import_type}")
        transaction_hooks = {}
        native_contract = (parsed.source_kind == "verified_lark_contract_capture"
                           and parsed.import_type == "contract_ledger")
        if native_contract and getattr(repository, "_dsn", ""):
            store = app.state.import_lifecycle_store
            claim_id = str(getattr(run, "apply_claim_id", "") or "")
            reauthorize = getattr(run, "reauthorize", None)
            pool = getattr(repository, "_pool", None)
            if (not isinstance(store, PostgresImportLifecycleStore)
                    or pool is None or store._pool is not pool
                    or not claim_id or not callable(reauthorize)
                    or not getattr(run, "confirmation_session_id", "")):
                raise ImportAuthorizationError("native import requires a durable claim and current session")

            async def validate_native_claim(cur, *, require_live=True):
                current = await reauthorize()
                if current != user:
                    raise ImportAuthorizationError("import confirmation identity changed")
                await _require_business_permission(
                    repository, current, action="import_contract_ledger", project_ids=[])
                await store.require_active_claim_in_transaction(
                    cur, run_id=run.run_id, org_id=user.org_id,
                    user_id=user.user_id, claim_id=claim_id, require_live=require_live)

            async def finalize_native_claim(cur, result):
                await validate_native_claim(cur, require_live=False)
                await store.mark_succeeded_in_transaction(
                    cur, run_id=run.run_id, org_id=user.org_id,
                    user_id=user.user_id, claim_id=claim_id, result=result)

            transaction_hooks = dict(validate_in_transaction=validate_native_claim,
                                     finalize_in_transaction=finalize_native_claim)
        return await apply_business_file_import(
            repository,
            parsed,
            user=user,
            impact=impacted,
            operation_id=request.operation_id,
            diagnostics_id=request.diagnostics_id,
            idempotency_key=idempotency_key,
            actor_session_id=((getattr(run, "confirmation_session_id", "") or request.actor_session_id)
                              if native_contract else request.actor_session_id),
            base_revision=request.base_revision,
            **transaction_hooks,
        )

    effective_secure_import_apply = secure_import_apply or apply_secure_file_import

    app.include_router(
        create_secure_file_import_router(
            app.state.secure_import_service,
            resolve_user=resolve_secure_import_user,
            require_session=require_secure_import_session,
            apply=effective_secure_import_apply,
        )
    )

    @app.post("/imports/files/{run_id}/confirm")
    async def confirm_file_import(run_id: str, request: Request) -> dict[str, Any]:
        user = await resolve_secure_import_user(request)
        body = await request.json()
        session_id = request.headers.get("X-CostFlow-Actor-Session-Id", "").strip()

        async def reauthorize():
            current = await resolve_secure_import_user(request)
            current_session = request.headers.get("X-CostFlow-Actor-Session-Id", "").strip()
            if current != user or current_session != session_id:
                raise ImportAuthorizationError("import confirmation identity or session changed")
            await require_secure_import_session(current, current_session)
            return current

        try:
            return await app.state.secure_import_service.confirm(
                run_id=run_id,
                token=str(body.get("preview_token") or ""),
                base_revision=int(body.get("base_revision")),
                user=user,
                org_id=ORG_ID,
                apply=effective_secure_import_apply,
                actor_session_id=session_id,
                reauthorize=reauthorize,
                ramp_resolutions=body.get("ramp_resolutions"),
                **({"source_contract_replacement": body["source_contract_replacement"]}
                   if "source_contract_replacement" in body else {}),
            )
        except ImportAuthorizationError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "business_permission_denied", "message": str(exc)},
            ) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "import_not_found", "message": str(exc)},
            ) from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(
                status_code=409, detail={"code": "import_conflict", "message": str(exc)}
            ) from exc

    @app.post("/imports/files/{run_id}/cancel")
    async def cancel_file_import(run_id: str, request: Request) -> dict[str, Any]:
        user = await resolve_secure_import_user(request)
        try:
            cancelled = await app.state.secure_import_service.cancel(
                run_id,
                user=user,
                org_id=ORG_ID,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail={"code": "import_not_found", "message": str(exc)}
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "import_conflict", "message": str(exc)},
            ) from exc
        return {"run_id": run_id, "status": cancelled["status"]}

    @app.post("/reports/generate-snapshot", response_model=ReportSnapshotResponse)
    async def generate_report_snapshot(
        body: ReportSnapshotCreateRequest,
        request: Request,
        idempotency_key: str = Header(default="", alias="Idempotency-Key"),
        actor_session_id: str = Header(default="", alias="X-CostFlow-Actor-Session-Id"),
        user: UserContext = Depends(_require_user),
    ) -> ReportSnapshotResponse:
        repository: BusinessRepository = app.state.repository
        _require_project_access(body.project_ids, user)
        await _require_business_permission(
            repository,
            user,
            action=ACTION_GENERATE_REPORTS,
            project_ids=body.project_ids,
        )
        operation_id, diagnostics_id = _ids(request)
        _apply_report_snapshot_write_contract(
            body,
            idempotency_key=idempotency_key,
            actor_session_id=actor_session_id,
        )
        return await repository.create_report_snapshot(
            body,
            user=user,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
        )

    @app.get("/reports", response_model=ReportSnapshotListResponse)
    async def list_report_snapshots(
        user: UserContext = Depends(_require_user),
        report_type: str = "",
        project_ids: list[str] = Query(default_factory=list),
        scope_type: str = "",
        scope_key: str = "",
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> ReportSnapshotListResponse:
        repository: BusinessRepository = app.state.repository
        return await repository.list_report_snapshots(
            user=user,
            report_type=report_type,
            project_ids=tuple(project_ids),
            scope_type=scope_type,
            scope_key=scope_key,
            limit=limit,
            offset=offset,
        )

    @app.get("/reports/{report_id}", response_model=ReportSnapshotResponse)
    async def read_report_snapshot(
        report_id: str,
        user: UserContext = Depends(_require_user),
    ) -> ReportSnapshotResponse:
        repository: BusinessRepository = app.state.repository
        try:
            response = await repository.get_report_snapshot(report_id, user=user)
        except ReportSnapshotNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "report_snapshot_not_found", "message": str(exc)},
            ) from exc
        return response

    if os.environ.get("BUSINESS_API_PROJECT_DIRECTORY_RUNTIME_ENABLED", "0") == "1":
        from .api_project_directory_runtime import install_project_directory_runtime
        from .api_source_nightly_worker import install_vendor_master_runtime
        install_project_directory_runtime(app, _require_user)
        install_vendor_master_runtime(app)
    if os.environ.get("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "0") == "1":
        from .source_contract_sync import install_source_contract_runtime
        install_source_contract_runtime(app, _require_user)

    if native_enabled:
        from costflow.integrations.native_approval_source import CHANNELS

        from .native_approval_schedule import install_native_schedule

        for template, channel in CHANNELS.items():
            install_native_schedule(app, _require_user, "payment" if channel == "payment_lark" else channel, template)
    return app


app = create_app()

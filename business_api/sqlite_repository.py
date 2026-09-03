"""SQLite bridge repository for staged business API bring-up.

This repository keeps the API contract stable while Phase 3 mutations are
still writing into a bridge SQLite database. It is not the final cloud
authority, but it moves desktop write paths behind the business API surface and
persists revisions / diagnostics / report snapshots in one place.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from costflow.db import open_db
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.project_views import (
    FIELD_OVERRIDE_PENDING_COST_NOTE,
    PROFILE_EDITABLE_FIELDS,
    _normalize_area_type,
    _stringify,
    fixed_columns_for_view,
)
from costflow.services.repository_adapters import (
    SQLiteProjectRepositoryAdapter,
    SQLiteVendorRepositoryAdapter,
)

from .jobs import execute_compute_job
from .models import (
    ClientDiagnosticItem,
    ClientDiagnosticListResponse,
    ClientDiagnosticRequest,
    ClientDiagnosticResponse,
    ComputeJobListResponse,
    ComputeJobResponse,
    ComputeJobRunItem,
    ComputeJobRunResponse,
    ComputeJobSummary,
    ImpactRule,
    MutationCommitResponse,
    MutationDryRunRequest,
    QueueCounts,
    QueuedJob,
    RecoverableMutationItem,
    RecoverableMutationListResponse,
    ReportSnapshotCreateRequest,
    ReportSnapshotListResponse,
    ReportSnapshotResponse,
    SourceImportRequest,
    SourceImportResponse,
    SourceMetaRecord,
    UserContext,
)
from .permissions import PermissionRule
from .repository import (
    ComputeJobNotFound,
    MutationRejected,
    ReportSnapshotNotFound,
    RevisionConflict,
    UnknownImpact,
    _assert_idempotent_replay_matches,
    _assert_idempotent_request_matches,
    _entity_key,
    _expected_revisions,
    _guard_revisions,
    _job_project_ids,
    _job_source_scope,
    _normalize_financial_decimal,
    _report_generated_at,
    _report_response,
    _report_snapshot_version,
    _report_summary,
    _source_import_request_payload,
    _source_meta_record,
    _stored_source_import_request_payload,
    _user_can_access_report,
    _user_can_cancel_compute_job,
    _user_can_observe_compute_job,
    _validate_typed_mutation_revision_contract,
)

SOURCE_TRANSACTION_COLUMNS = (
    "source_key",
    "record_key",
    "flow_type",
    "request_no",
    "status",
    "desc_project",
    "has_attachment",
    "url",
    "attachment_count",
    "desc_reason",
    "desc_details",
    "desc_cost_code",
    "sw_cost_code",
    "payer",
    "payee",
    "amount",
    "flow_split_amount",
    "sw_split_amount",
    "d_door_numbers",
    "fg_door_numbers",
    "desc_project_addr",
    "sw_project_addr",
    "split_row_type",
    "split_basis",
    "remark",
    "source_artifact_path",
    "source_sheet",
    "source_row",
    "source_record_id",
    "imported_at",
    "updated_at",
    "raw_json",
    "source_batch_id",
)

_PROJECT_HIDDEN_UID_FIELDS = {"project_uid", "hidden_project_uid", "project_hidden_uid"}
_VENDOR_HIDDEN_UID_FIELDS = {"vendor_uid", "hidden_vendor_uid", "vendor_hidden_uid"}
_SUB_ROW_LABEL = "\u5b50\u884c"


class SQLiteBusinessRepository:
    def __init__(self, db_path: str, *, org_id: str = LOCAL_ORG_ID) -> None:
        self.db = open_db(db_path)
        self.org_id = org_id
        self.projects = SQLiteProjectRepositoryAdapter(self.db, org_id=org_id)
        self.vendors = SQLiteVendorRepositoryAdapter(self.db, org_id=org_id)
        self._lock = asyncio.Lock()
        self._ensure_tables()

    async def commit_mutation(
        self,
        body: MutationDryRunRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> MutationCommitResponse:
        if impact.operation == "*":
            raise UnknownImpact
        _validate_typed_mutation_revision_contract(body)
        entity_key = _entity_key(body, user_id=user.user_id)
        expected_revisions = _expected_revisions(body, primary_entity_key=entity_key)
        idempotency_key = str(body.idempotency_key or body.client_mutation_id or "").strip()
        async with self._lock:
            with self.db.transaction(suppress_outbox=True):
                existing = self._mutation_by_idempotency_key(idempotency_key)
                if existing is not None:
                    _assert_idempotent_replay_matches(existing, body, user=user)
                    return self._mutation_response_from_row(existing)
                current_revisions: dict[str, int] = {}
                for revision_key, expected_revision in expected_revisions:
                    current_revision = self._revision(revision_key)
                    if expected_revision != current_revision:
                        raise RevisionConflict(
                            current_revision,
                            entity_key=revision_key,
                            expected_revision=expected_revision,
                        )
                    current_revisions[revision_key] = current_revision
                self._apply_mutation(body, user=user)
                next_revisions = {
                    revision_key: current_revision + 1
                    for revision_key, current_revision in current_revisions.items()
                }
                audit_id = uuid.uuid4().hex
                queued_jobs = self._insert_mutation_metadata(
                    body=body,
                    user=user,
                    impact=impact,
                    entity_key=entity_key,
                    guard_revisions=dict(_guard_revisions(body, primary_entity_key=entity_key)),
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    revision=next_revisions.get(entity_key, 0),
                    revision_updates=next_revisions,
                )
        return MutationCommitResponse(
            revision=next_revisions.get(entity_key, 0),
            audit_id=audit_id,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            impacted=impact,
            queued_jobs=queued_jobs,
        )

    async def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> RecoverableMutationListResponse:
        async with self._lock:
            rows = self.db.fetchall(
                """
                SELECT mutation.*, revision.revision AS expected_revision
                FROM business_mutations mutation
                JOIN business_revisions revision
                  ON revision.entity_key = mutation.entity_key
                WHERE mutation.audit_id = (
                    SELECT latest.audit_id
                    FROM business_mutations latest
                    WHERE latest.entity_key = mutation.entity_key
                    ORDER BY latest.created_at DESC, latest.audit_id DESC
                    LIMIT 1
                )
                  AND mutation.operation = 'delete'
                  AND mutation.entity_type <> ''
                  AND mutation.entity_id <> ''
                ORDER BY mutation.created_at DESC, mutation.audit_id DESC
                LIMIT ? OFFSET ?
                """,
                (int(limit) + 1, int(offset)),
            )
        page = [dict(row) for row in rows]
        return RecoverableMutationListResponse(
            items=[
                RecoverableMutationItem(
                    audit_id=str(row.get("audit_id") or ""),
                    operation_id=str(row.get("operation_id") or ""),
                    diagnostics_id=str(row.get("diagnostics_id") or ""),
                    user_id=str(row.get("user_id") or ""),
                    entity_key=str(row.get("entity_key") or ""),
                    entity_type=str(row.get("entity_type") or ""),
                    entity_id=str(row.get("entity_id") or ""),
                    expected_revision=int(row.get("expected_revision") or 0),
                    payload=dict(_json_loads(row.get("payload_json"), default={})),
                    created_at=str(row.get("created_at") or ""),
                )
                for row in page[:limit]
            ],
            limit=limit,
            offset=offset,
            has_more=len(page) > limit,
        )

    async def record_client_diagnostic(
        self,
        body: ClientDiagnosticRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ClientDiagnosticResponse:
        created_at = _utc_now()
        context_json = _json(body.context)
        async with self._lock:
            with self.db.transaction(suppress_outbox=True):
                self.db.execute(
                    """
                    INSERT OR REPLACE INTO business_diagnostics(
                        diagnostics_id,
                        operation_id,
                        user_id,
                        severity,
                        component,
                        message,
                        context_json,
                        redacted,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        diagnostics_id,
                        operation_id,
                        user.user_id,
                        body.severity,
                        body.component,
                        body.message,
                        context_json,
                        1 if body.redacted else 0,
                        created_at,
                    ),
                )
        return ClientDiagnosticResponse(diagnostics_id=diagnostics_id)

    async def list_client_diagnostics(
        self,
        *,
        user_id: str = "",
        component: str = "",
        severity: str = "",
        machine_id: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> ClientDiagnosticListResponse:
        where = ["1 = 1"]
        params: list[object] = []
        if user_id:
            where.append("user_id = ?")
            params.append(user_id)
        if component:
            where.append("component = ?")
            params.append(component)
        if severity:
            where.append("severity = ?")
            params.append(severity)
        params.extend([limit + 1, offset])
        async with self._lock:
            rows = self.db.fetchall(
                f"""
                SELECT diagnostics_id,
                       operation_id,
                       user_id,
                       severity,
                       component,
                       message,
                       context_json,
                       redacted,
                       created_at
                FROM business_diagnostics
                WHERE {" AND ".join(where)}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                tuple(params),
            )
        items: list[ClientDiagnosticItem] = []
        for row in rows:
            context = _json_loads(row["context_json"], default={})
            if machine_id and str(context.get("machine_id") or "") != machine_id:
                continue
            items.append(
                ClientDiagnosticItem(
                    diagnostics_id=str(row["diagnostics_id"] or ""),
                    operation_id=str(row["operation_id"] or ""),
                    user_id=str(row["user_id"] or ""),
                    severity=str(row["severity"] or ""),
                    component=str(row["component"] or ""),
                    message=str(row["message"] or ""),
                    context=dict(context),
                    redacted=bool(row["redacted"]),
                    created_at=str(row["created_at"] or ""),
                )
            )
        return ClientDiagnosticListResponse(
            items=items[:limit],
            limit=limit,
            offset=offset,
            has_more=len(items) > limit,
        )

    async def import_source(
        self,
        body: SourceImportRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> SourceImportResponse:
        if impact.operation == "*":
            raise UnknownImpact
        source_key = str(body.source_key or "").strip()
        if not source_key:
            raise ValueError("source_key is required")
        source_kind = str(body.source_kind or "").strip()
        if source_kind != "source_rows":
            raise UnknownImpact
        entity_key = f"{source_kind}:{source_key}"
        idempotency_key = str(body.idempotency_key or body.client_import_id or "").strip()
        source_batch_id = uuid.uuid4().hex
        async with self._lock:
            with self.db.transaction(suppress_outbox=True) as conn:
                if idempotency_key:
                    existing = self._mutation_by_idempotency_key(idempotency_key)
                    if existing is not None:
                        _assert_idempotent_request_matches(
                            existing,
                            user_id=user.user_id,
                            operation="import",
                            entity_type=source_kind,
                            entity_id=source_key,
                            payload=_source_import_request_payload(body),
                            stored_payload=_stored_source_import_request_payload(
                                existing["payload_json"]
                            ),
                        )
                        return self._source_import_response_from_row(existing)
                current_revision = self._revision(entity_key)
                if int(body.base_revision) != current_revision:
                    raise RevisionConflict(
                        current_revision,
                        entity_key=entity_key,
                        expected_revision=int(body.base_revision),
                    )
                updated_at = time.time()
                rows_imported = self._replace_source_transactions(
                    conn,
                    source_key,
                    body.rows,
                    source_batch_id=source_batch_id,
                    source_kind=source_kind,
                    source_detail=str(body.source_detail or "").strip(),
                    rows_skipped=max(0, int(body.rows_skipped or 0)),
                    imported_at=updated_at,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    import_mode=body.import_mode,
                )
                next_revision = current_revision + 1
                audit_id = uuid.uuid4().hex
                payload = body.model_dump(mode="python")
                payload["source_batch_id"] = source_batch_id
                mutation_body = MutationDryRunRequest(
                    operation="import",
                    entity_type=source_kind,
                    entity_id=source_key,
                    base_revision=body.base_revision,
                    payload=payload,
                    client_mutation_id=body.client_import_id or idempotency_key,
                    actor_session_id=body.actor_session_id,
                    idempotency_key=idempotency_key,
                )
                queued_jobs = self._insert_mutation_metadata(
                    body=mutation_body,
                    user=user,
                    impact=impact,
                    entity_key=entity_key,
                    guard_revisions=None,
                    audit_id=audit_id,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    revision=next_revision,
                    source_detail=body.source_detail,
                    rows_imported=rows_imported,
                    rows_skipped=body.rows_skipped,
                )
                source_meta = _source_meta_record(
                    source_key=source_key,
                    source_detail=body.source_detail,
                    rows_imported=rows_imported,
                    updated_at=updated_at,
                    source_kind=source_kind,
                )
                self.db.execute(
                    """
                    INSERT OR REPLACE INTO data_source_meta(
                        source_key,
                        updated_at,
                        status,
                        detail,
                        excel_path
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        source_meta.source_key,
                        float(source_meta.updated_at),
                        source_meta.status,
                        source_meta.detail,
                        source_meta.excel_path,
                    ),
                )
        return SourceImportResponse(
            revision=next_revision,
            source_kind=body.source_kind,
            source_key=source_key,
            source_batch_id=source_batch_id,
            rows_imported=rows_imported,
            rows_skipped=body.rows_skipped,
            source_meta=source_meta,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            impacted=impact,
            queued_jobs=queued_jobs,
        )

    async def source_revision(self, *, source_kind: str, source_key: str) -> int:
        entity_key = f"{str(source_kind or '').strip()}:{str(source_key or '').strip()}"
        return self._revision(entity_key)

    async def preview_source_import(
        self,
        *,
        source_key: str,
        incoming_record_keys: tuple[str, ...],
        import_mode: str,
    ) -> dict[str, object]:
        incoming = {str(key) for key in incoming_record_keys if str(key)}
        rows = self.db.fetchall(
            """SELECT record_key FROM source_transactions
            WHERE source_key=?""",
            (str(source_key),),
        )
        existing = {str(row["record_key"]) for row in rows}
        missing = existing - incoming if import_mode == "snapshot" else set()
        unsafe: set[str] = set()
        if missing:
            placeholders = ",".join("?" for _ in missing)
            manual_rows = self.db.fetchall(
                f"""SELECT DISTINCT source.record_key
                FROM source_transactions source
                JOIN split_rows manual
                  ON manual.record_id=CAST(source.source_record_id AS INTEGER)
                WHERE source.source_key=? AND source.record_key IN ({placeholders})
                  AND COALESCE(manual.is_user_modified,0)=1""",
                (str(source_key), *tuple(sorted(missing))),
            )
            unsafe.update(str(row["record_key"]) for row in manual_rows)
        return {
            "existing_rows": len(existing),
            "reliable_matches": len(existing & incoming),
            "new_rows": len(incoming - existing),
            "missing_rows": len(missing),
            "missing_record_keys": sorted(missing)[:100],
            "unsafe_manual_state_migrations": sorted(unsafe)[:100],
        }

    async def permission_rules(self, *, user_id: str, action: str) -> list[PermissionRule]:
        rows = self.db.fetchall(
            """
            SELECT action, effect, scope_type, scope_value
            FROM cloud_permission_rules
            WHERE org_id=? AND subject_type='user' AND subject_id=? AND action=?
              AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, str(user_id or "").strip(), str(action or "").strip()),
        )
        return [
            PermissionRule(
                action=str(row["action"] or ""),
                effect=str(row["effect"] or "allow"),
                scope_type=str(row["scope_type"] or "global"),
                scope_value=str(row["scope_value"] or ""),
            )
            for row in rows
        ]

    async def project_type(self, *, project_id: str) -> str:
        row = self.db.fetchone(
            """
            SELECT project_type
            FROM cloud_project_profile
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, str(project_id or "").strip()),
        )
        return str(row["project_type"] or "") if row else ""

    async def project_cost_owner(self, *, project_id: str) -> str:
        row = self.db.fetchone(
            """
            SELECT cost_owner
            FROM cloud_project_profile
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, str(project_id or "").strip()),
        )
        return str(row["cost_owner"] or "") if row else ""

    async def queue_counts(self) -> QueueCounts:
        counts = QueueCounts()
        rows = self.db.fetchall(
            """
            SELECT status, COUNT(*) AS n
            FROM business_compute_jobs
            GROUP BY status
            """
        )
        for row in rows:
            status = str(row["status"] or "")
            count = int(row["n"] or 0)
            if status == "queued":
                counts.queued = count
            elif status == "running":
                counts.running = count
            elif status == "failed":
                counts.failed = count
            elif status == "done":
                counts.done = count
            elif status == "cancelled":
                counts.cancelled = count
        return counts

    async def get_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        row = self.db.fetchone(
            """
            SELECT job.*, (SELECT mutation.user_id FROM business_mutations mutation
                            WHERE mutation.audit_id=job.audit_id) AS owner_user_id
            FROM business_compute_jobs job
            WHERE job.job_id=?
            """,
            (str(job_id or "").strip(),),
        )
        if row is None:
            raise ComputeJobNotFound(str(job_id))
        summary = _compute_job_summary(row)
        if not _user_can_observe_compute_job(
            tuple(summary.project_ids),
            user,
            owner_user_id=str(row["owner_user_id"] or ""),
        ):
            raise ComputeJobNotFound(str(job_id))
        return _compute_job_response(row)

    async def cancel_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        clean_job_id = str(job_id or "").strip()
        row = self.db.fetchone(
            """
            SELECT job.*, mutation.user_id AS owner_user_id
            FROM business_compute_jobs job
            JOIN business_mutations mutation ON mutation.audit_id=job.audit_id
            WHERE job.job_id=?
            """,
            (clean_job_id,),
        )
        if row is None:
            raise ComputeJobNotFound(clean_job_id)
        summary = _compute_job_summary(row)
        if not _user_can_cancel_compute_job(
            tuple(summary.project_ids),
            user,
            owner_user_id=str(row["owner_user_id"] or ""),
        ):
            raise ComputeJobNotFound(clean_job_id)
        if summary.status == "cancelled":
            return _compute_job_response(row)
        if summary.status not in {"queued", "failed", "leased", "running"}:
            raise MutationRejected(409, "compute_job_not_cancellable", "compute job is terminal")
        now = _utc_now()
        with self.db.transaction(suppress_outbox=True):
            if summary.status in {"queued", "failed"}:
                self.db.execute(
                    """
                    UPDATE business_compute_jobs
                    SET status='cancelled',cancel_requested_at=?,cancel_requested_by=?,
                        cancelled_at=?,progress_stage='cancelled',progress_updated_at=?
                    WHERE job_id=? AND status IN ('queued','failed')
                    """,
                    (now, user.user_id, now, now, clean_job_id),
                )
            else:
                self.db.execute(
                    """
                    UPDATE business_compute_jobs
                    SET cancel_requested_at=COALESCE(cancel_requested_at,?),
                        cancel_requested_by=?,progress_updated_at=?
                    WHERE job_id=? AND status IN ('leased','running')
                    """,
                    (now, user.user_id, now, clean_job_id),
                )
        updated = self.db.fetchone("SELECT * FROM business_compute_jobs WHERE job_id=?", (clean_job_id,))
        if updated is None:
            raise ComputeJobNotFound(clean_job_id)
        return _compute_job_response(updated)

    async def list_compute_jobs(
        self,
        *,
        user: UserContext,
        status: str = "",
        job_type: str = "",
        project_ids: tuple[str, ...] = (),
        source_key: str = "",
        source_batch_id: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> ComputeJobListResponse:
        rows = self.db.fetchall(
            """
            SELECT job.*, (SELECT mutation.user_id FROM business_mutations mutation
                            WHERE mutation.audit_id=job.audit_id) AS owner_user_id
            FROM business_compute_jobs job
            ORDER BY job.created_at DESC, job.job_id DESC
            """
        )
        visible_rows = [
            row
            for row in rows
            if _user_can_observe_compute_job(
                tuple(_compute_job_summary(row).project_ids),
                user,
                owner_user_id=str(row["owner_user_id"] or ""),
            )
        ]
        items = [_compute_job_summary(row) for row in visible_rows]
        clean_status = str(status or "").strip()
        clean_job_type = str(job_type or "").strip()
        clean_project_ids = tuple(
            str(project_id or "").strip() for project_id in project_ids if str(project_id).strip()
        )
        clean_source_key = str(source_key or "").strip()
        clean_source_batch_id = str(source_batch_id or "").strip()
        if clean_status:
            items = [item for item in items if item.status == clean_status]
        if clean_job_type:
            items = [item for item in items if item.job_type == clean_job_type]
        if clean_project_ids:
            required = set(clean_project_ids)
            items = [item for item in items if required.issubset(set(item.project_ids))]
        if clean_source_key:
            items = [item for item in items if item.source_key == clean_source_key]
        if clean_source_batch_id:
            items = [item for item in items if item.source_batch_id == clean_source_batch_id]
        bounded_offset = max(0, int(offset or 0))
        bounded_limit = max(1, min(int(limit or 50), 200))
        window = items[bounded_offset : bounded_offset + bounded_limit + 1]
        return ComputeJobListResponse(
            items=window[:bounded_limit],
            limit=bounded_limit,
            offset=bounded_offset,
            has_more=len(window) > bounded_limit,
        )

    async def run_queued_compute_jobs(
        self,
        *,
        max_jobs: int = 50,
        target_job_ids: tuple[str, ...] = (),
    ) -> ComputeJobRunResponse:
        bounded_limit = max(1, min(int(max_jobs or 50), 200))
        clean_targets = tuple(
            str(job_id or "").strip() for job_id in target_job_ids
        )
        if clean_targets and (
            any(not job_id for job_id in clean_targets)
            or len(set(clean_targets)) != len(clean_targets)
            or len(clean_targets) > bounded_limit
        ):
            raise ValueError(
                "target_job_ids must be unique, non-empty and within max_jobs"
            )
        items: list[ComputeJobRunItem] = []
        with self.db.transaction(suppress_outbox=True):
            if clean_targets:
                placeholders = ",".join("?" for _value in clean_targets)
                rows = self.db.fetchall(
                    f"""
                    SELECT job_id, job_type
                    FROM business_compute_jobs
                    WHERE status='queued' AND job_id IN ({placeholders})
                    """,
                    clean_targets,
                )
                rows_by_id = {
                    str(row["job_id"] or ""): row for row in rows
                }
                if set(rows_by_id) != set(clean_targets):
                    return ComputeJobRunResponse()
                rows = [rows_by_id[job_id] for job_id in clean_targets]
            else:
                rows = self.db.fetchall(
                    """
                    SELECT job_id, job_type
                    FROM business_compute_jobs
                    WHERE status='queued'
                    ORDER BY created_at, job_id
                    LIMIT ?
                    """,
                    (bounded_limit,),
                )
            for row in rows:
                result = execute_compute_job(str(row["job_type"] or ""))
                job_id = str(row["job_id"] or "")
                self.db.execute(
                    """
                    UPDATE business_compute_jobs
                    SET status=?, attempts=attempts+1, locked_at=?, finished_at=?, last_error=?
                    WHERE job_id=? AND status='queued'
                    """,
                    (
                        result.status,
                        _utc_now(),
                        _utc_now(),
                        "" if result.status == "done" else result.detail,
                        job_id,
                    ),
                )
                items.append(
                    ComputeJobRunItem(
                        job_id=job_id,
                        job_type=str(row["job_type"] or ""),
                        status=result.status,  # type: ignore[arg-type]
                        detail=result.detail,
                    )
                )
        return ComputeJobRunResponse(
            attempted=len(items),
            completed=sum(1 for item in items if item.status == "done"),
            failed=sum(1 for item in items if item.status == "failed"),
            items=items,
        )

    async def create_report_snapshot(
        self,
        body: ReportSnapshotCreateRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ReportSnapshotResponse:
        del operation_id, diagnostics_id
        project_ids = tuple(str(pid) for pid in body.project_ids if str(pid).strip())
        if project_ids and not _user_can_access_report(project_ids, user):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot create a report snapshot for the requested project scope",
            )
        generated_by = str(user.display_name or user.user_id or "").strip() or user.user_id
        generated_at = _report_generated_at(body)
        snapshot_version = _report_snapshot_version(
            body,
            generated_by=generated_by,
            generated_at=generated_at,
        )
        idempotency_key = str(body.idempotency_key or body.client_snapshot_id or "").strip()
        report_id = uuid.uuid4().hex
        created_at = _utc_now()
        async with self._lock:
            with self.db.transaction(suppress_outbox=True):
                if idempotency_key:
                    existing = self._report_by_idempotency_key(idempotency_key)
                    if existing is not None:
                        return _report_response(_stored_report(existing))
                self.db.execute(
                    """
                    INSERT INTO business_report_snapshots(
                        report_id,
                        client_snapshot_id,
                        actor_session_id,
                        idempotency_key,
                        report_type,
                        title,
                        snapshot_version,
                        generated_at,
                        generated_by,
                        scope_type,
                        scope_key,
                        project_ids_json,
                        source_snapshot_versions_json,
                        payload_json,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        report_id,
                        str(body.client_snapshot_id or idempotency_key).strip(),
                        str(body.actor_session_id or "").strip(),
                        idempotency_key,
                        body.report_type,
                        body.title,
                        snapshot_version,
                        generated_at,
                        generated_by,
                        str(body.scope_type or "project"),
                        str(body.scope_key or ""),
                        _json(list(project_ids)),
                        _json(body.source_snapshot_versions),
                        _json(body.payload),
                        created_at,
                    ),
                )
        row = self._report_row(report_id)
        if row is None:
            raise ReportSnapshotNotFound(report_id)
        return _report_response(_stored_report(row))

    async def get_report_snapshot(
        self,
        report_id: str,
        *,
        user: UserContext,
    ) -> ReportSnapshotResponse:
        row = self._report_row(report_id)
        if row is None:
            raise ReportSnapshotNotFound(str(report_id))
        stored = _stored_report(row)
        if not _user_can_access_report(stored.project_ids, user):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot access this report snapshot",
            )
        return _report_response(stored)

    async def list_report_snapshots(
        self,
        *,
        user: UserContext,
        report_type: str = "",
        project_ids: tuple[str, ...] = (),
        scope_type: str = "",
        scope_key: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> ReportSnapshotListResponse:
        clean_project_ids = tuple(str(pid) for pid in project_ids if str(pid).strip())
        if clean_project_ids and not _user_can_access_report(clean_project_ids, user):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot list report snapshots for the requested project scope",
            )
        rows = self.db.fetchall(
            """
            SELECT *
            FROM business_report_snapshots
            ORDER BY created_at DESC, report_id DESC
            """
        )
        items = [_stored_report(row) for row in rows]
        if report_type:
            items = [item for item in items if item.report_type == report_type]
        if scope_type:
            items = [item for item in items if item.scope_type == scope_type]
        if scope_key:
            items = [item for item in items if item.scope_key == scope_key]
        if clean_project_ids:
            required = set(clean_project_ids)
            items = [item for item in items if required.issubset(set(item.project_ids))]
        items = [item for item in items if _user_can_access_report(item.project_ids, user)]
        bounded_offset = max(0, int(offset or 0))
        bounded_limit = max(1, min(int(limit or 50), 200))
        window = items[bounded_offset : bounded_offset + bounded_limit + 1]
        return ReportSnapshotListResponse(
            items=[_report_summary(item) for item in window[:bounded_limit]],
            limit=bounded_limit,
            offset=bounded_offset,
            has_more=len(window) > bounded_limit,
        )

    def _apply_mutation(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        entity_type = str(body.entity_type or "").strip()
        allowed_operation = (
            body.operation == "upsert"
            or (entity_type in {"project_master", "vendor_master"} and body.operation == "delete")
            or (
                entity_type == "project_budget_version"
                and body.operation
                in {
                    "set_current",
                    "soft_delete",
                    "restore",
                    "update_current",
                    "hard_delete",
                    "rename",
                }
            )
        )
        if not allowed_operation:
            raise MutationRejected(
                400,
                "unsupported_operation",
                f"unsupported mutation operation: {body.operation}",
            )
        if entity_type == "project_master":
            self._apply_project_master(body, user=user)
            return
        if entity_type == "vendor_master":
            self._apply_vendor_master(body, user=user)
            return
        if entity_type == "project_profile":
            self._apply_project_profile(body, user=user)
            return
        if entity_type == "project_cost_override":
            self._apply_project_cost_override(body, user=user)
            return
        if entity_type == "cost_code_override":
            self._apply_cost_code_override(body, user=user)
            return
        if entity_type == "project_budget_version":
            self._apply_project_budget_version(body, user=user)
            return
        if entity_type == "custom_cell_value":
            self._apply_custom_cell_value(body, user=user)
            return
        if entity_type == "custom_column":
            self._apply_custom_column(body, user=user)
            return
        if entity_type == "contract_row_override":
            self._apply_contract_row_override(body, user=user)
            return
        if entity_type == "off_process_cost":
            self._apply_off_process_cost(body, user=user)
            return
        raise MutationRejected(
            400,
            "unsupported_entity_type",
            f"unsupported staged bridge mutation entity: {entity_type}",
        )

    def _apply_project_master(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        project_uid = str(body.entity_id or "").strip()
        if not project_uid:
            raise MutationRejected(400, "entity_id_required", "project_uid is required")
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        current = self.projects.get_project(project_uid)
        if body.operation == "delete":
            if current is None:
                raise MutationRejected(
                    404, "entity_not_found", "project master row no longer exists"
                )
            self._soft_delete_project_row(project_uid=project_uid)
            return
        if current is None:
            field_key = str(body.payload.get("field_key") or "").strip()
            new_value = str(body.payload.get("new_value") or "").strip()
            if field_key != "project_info_project_name":
                raise MutationRejected(
                    404, "entity_not_found", "project master row no longer exists"
                )
            if not new_value:
                raise MutationRejected(400, "project_name_required", "project name is required")
            if any(item.project_name == new_value for item in self.projects.list_projects()):
                raise MutationRejected(
                    409, "duplicate_project_name", f"Project name {new_value} already exists."
                )
            self._create_project_row(
                project_uid=project_uid,
                project_number=str(body.payload.get("project_number") or project_uid).strip(),
                project_name=new_value,
            )
            return
        field_key = str(body.payload.get("field_key") or "").strip()
        new_value = str(body.payload.get("new_value") or "").strip()
        if field_key in _PROJECT_HIDDEN_UID_FIELDS:
            raise MutationRejected(
                400, "hidden_uid_field", "Project UID is hidden and cannot be edited"
            )
        if field_key == "project_info_project_name":
            if not new_value:
                raise MutationRejected(400, "project_name_required", "project name is required")
            if any(
                item.project_uid != project_uid and item.project_name == new_value
                for item in self.projects.list_projects()
            ):
                raise MutationRejected(
                    409,
                    "duplicate_project_name",
                    f"Project name {new_value} already exists.",
                )
            self._rename_project_row(project_uid=project_uid, project_name=new_value)
            return
        if field_key == "project_info_project_id":
            if new_value and any(
                item.project_uid != project_uid and item.project_number == new_value
                for item in self.projects.list_projects()
            ):
                raise MutationRejected(
                    409,
                    "duplicate_project_number",
                    f"Project number {new_value} already exists.",
                )
            self._set_project_number_row(project_uid=project_uid, project_number=new_value)
            return
        if field_key == "project_info_is_sub_row":
            self._set_project_sub_row_row(
                project_uid=project_uid,
                is_sub_row=_is_sub_row(new_value),
            )
            return
        raise MutationRejected(
            400,
            "unsupported_field",
            f"unsupported project master field: {field_key}",
        )

    def _apply_vendor_master(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        if not _user_can_edit_global_master(user):
            raise MutationRejected(
                403,
                "vendor_access_denied",
                "user cannot edit supplier master data",
            )
        field_key = str(body.payload.get("field_key") or "").strip()
        new_value = str(body.payload.get("new_value") or "").strip()
        vendor_uid = str(body.entity_id or "").strip()
        current = self.vendors.get_vendor(vendor_uid) if vendor_uid else None
        if body.operation == "delete":
            if not vendor_uid:
                raise MutationRejected(400, "entity_id_required", "vendor_uid is required")
            if current is None:
                raise MutationRejected(
                    404, "entity_not_found", "vendor master row no longer exists"
                )
            self._soft_delete_vendor_row(vendor_uid=vendor_uid)
            return
        if field_key in _VENDOR_HIDDEN_UID_FIELDS:
            raise MutationRejected(
                400, "hidden_uid_field", "Vendor UID is hidden and cannot be edited"
            )
        if not vendor_uid and field_key in {"vendor_id", "supplier_name"}:
            self._create_vendor(field_key=field_key, new_value=new_value, body=body)
            return
        if not vendor_uid:
            raise MutationRejected(400, "entity_id_required", "vendor_uid is required")
        if current is None and field_key in {"vendor_id", "supplier_name"}:
            self._create_vendor(
                field_key=field_key,
                new_value=new_value,
                body=body,
                vendor_uid=vendor_uid,
            )
            return
        if current is None:
            raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")
        if field_key == "supplier_name":
            if not new_value:
                raise MutationRejected(400, "vendor_name_required", "vendor name is required")
            if any(
                item.vendor_uid != vendor_uid and item.vendor_name == new_value
                for item in self.vendors.list_vendors()
            ):
                raise MutationRejected(
                    409,
                    "duplicate_vendor_name",
                    f"Vendor name {new_value} already exists.",
                )
            self._rename_vendor_row(vendor_uid=vendor_uid, vendor_name=new_value)
            return
        if field_key == "vendor_id":
            if new_value and any(
                item.vendor_uid != vendor_uid and item.vendor_number == new_value
                for item in self.vendors.list_vendors()
            ):
                raise MutationRejected(
                    409,
                    "duplicate_vendor_number",
                    f"Vendor number {new_value} already exists.",
                )
            self._set_vendor_number_row(vendor_uid=vendor_uid, vendor_number=new_value)
            return
        if field_key == "vendor_scope_of_work":
            self._set_vendor_scope_row(vendor_uid=vendor_uid, scope_of_work=new_value)
            return
        raise MutationRejected(
            400,
            "unsupported_field",
            f"unsupported vendor master field: {field_key}",
        )

    def _apply_project_profile(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        project_uid = str(body.entity_id or "").strip()
        if not project_uid:
            raise MutationRejected(400, "entity_id_required", "project_uid is required")
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        if self.projects.get_project(project_uid) is None:
            raise MutationRejected(404, "entity_not_found", "project row no longer exists")
        field_key = str(body.payload.get("field_key") or "").strip()
        if field_key not in PROFILE_EDITABLE_FIELDS:
            raise MutationRejected(
                400,
                "unsupported_field",
                f"unsupported project profile field: {field_key}",
            )
        self._set_project_profile_field_row(
            project_uid=project_uid,
            field_key=field_key,
            value=body.payload.get("new_value"),
        )

    def _apply_project_cost_override(
        self, body: MutationDryRunRequest, *, user: UserContext
    ) -> None:
        entity_id = str(body.entity_id or "").strip()
        field_key = str(body.payload.get("field_key") or "").strip()
        project_uid = str(body.payload.get("project_id") or "").strip()
        if not project_uid and entity_id:
            project_uid = entity_id.partition(":")[0].strip()
        if not field_key and entity_id:
            field_key = entity_id.partition(":")[2].strip()
        if not project_uid:
            raise MutationRejected(400, "entity_id_required", "project_uid is required")
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        if self.projects.get_project(project_uid) is None:
            raise MutationRejected(404, "entity_not_found", "project row no longer exists")
        # Pending amounts are owned by L1 cost-code facts.  The retired
        # project-level amount row may remain for audit/history, but new bridge
        # mutations cannot create or reactivate it.  The free-text note stays
        # independently editable.
        if field_key != FIELD_OVERRIDE_PENDING_COST_NOTE:
            raise MutationRejected(
                400,
                "unsupported_field",
                f"unsupported project cost override field: {field_key}",
            )
        self._set_project_cost_override_row(
            project_uid=project_uid,
            field_key=field_key,
            value=body.payload.get("new_value"),
            default_value_at_edit=body.payload.get("default_value_at_edit"),
            reason=body.payload.get("reason"),
        )

    def _apply_cost_code_override(
        self, body: MutationDryRunRequest, *, user: UserContext
    ) -> None:
        from costflow.cost_rollup import code_level

        project_uid, cost_code, field_key = _canonical_entity_parts(
            body,
            "project_id",
            "cost_code",
            "field_key",
            require_payload_keys=True,
        )
        if field_key not in {"unincurred", "unincurred_remark"}:
            raise MutationRejected(
                400,
                "unsupported_field",
                "unsupported cost-code override field",
            )
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        if self.projects.get_project(project_uid) is None:
            raise MutationRejected(404, "entity_not_found", "project row no longer exists")

        dictionary_row = self.db.fetchone(
            """
            SELECT code, description, level
            FROM cloud_cost_code_dict
            WHERE org_id=? AND code=? AND COALESCE(is_deleted,0)=0
              AND NULLIF(TRIM(COALESCE(description,'')),'') IS NOT NULL
            """,
            (self.org_id, cost_code),
        )
        if dictionary_row is None:
            raise MutationRejected(
                404,
                "cost_code_not_found",
                "cost code and English description are not authoritative",
            )
        authoritative_level = int(dictionary_row["level"] or code_level(cost_code) or 0)
        try:
            claimed_level = int(body.payload.get("cost_code_level") or 0)
        except (TypeError, ValueError) as exc:
            raise MutationRejected(
                400,
                "invalid_cost_code_level",
                "cost code level must be an integer",
            ) from exc
        if claimed_level != authoritative_level:
            raise MutationRejected(
                409,
                "cost_code_level_changed",
                "cost code level changed; refresh and retry",
            )
        if field_key == "unincurred" and authoritative_level not in {1, 2, 3}:
            raise MutationRejected(
                400,
                "unsupported_cost_code_level",
                "pending cost is editable only on standard level 1, 2, or 3 headers",
            )

        value = _stringify(body.payload.get("new_value"))
        if field_key == "unincurred":
            if not value.strip():
                value = "0"
            else:
                try:
                    value = _normalize_financial_decimal(value)
                except ValueError as exc:
                    raise MutationRejected(400, "invalid_amount", str(exc)) from exc

        self._set_cost_code_override_row(
            project_uid=project_uid,
            cost_code=cost_code,
            field_key=field_key,
            cost_code_level=authoritative_level,
            value=value,
            default_value_at_edit=body.payload.get("default_value_at_edit"),
            reason=body.payload.get("reason"),
            actor_id=user.user_id,
        )

    def _apply_project_budget_version(
        self, body: MutationDryRunRequest, *, user: UserContext
    ) -> None:
        project_uid = str(body.payload.get("project_id") or body.entity_id or "").strip()
        if not project_uid:
            raise MutationRejected(400, "project_id_required", "project_id is required")
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        if self.projects.get_project(project_uid) is None:
            raise MutationRejected(404, "entity_not_found", "project row no longer exists")
        if body.operation == "set_current":
            version_id = str(body.payload.get("version_id") or "").strip()
            if not version_id:
                raise MutationRejected(400, "version_id_required", "version_id is required")
            if not self._set_current_project_budget_version_row(
                project_uid=project_uid,
                version_id=version_id,
            ):
                raise MutationRejected(
                    404,
                    "entity_not_found",
                    "budget version row no longer exists",
                )
            return
        if body.operation == "soft_delete":
            if not self._set_project_budget_tab_deleted_state(
                project_uid=project_uid,
                is_deleted=True,
            ):
                raise MutationRejected(
                    404,
                    "entity_not_found",
                    "budget tab row no longer exists",
                )
            return
        if body.operation == "restore":
            if not self._set_project_budget_tab_deleted_state(
                project_uid=project_uid,
                is_deleted=False,
            ):
                raise MutationRejected(
                    404,
                    "entity_not_found",
                    "deleted budget tab row no longer exists",
                )
            return
        if body.operation == "update_current":
            if not self._update_current_project_budget_version_row(
                project_uid=project_uid,
                payload=body.payload,
            ):
                raise MutationRejected(
                    404,
                    "entity_not_found",
                    "current budget version row no longer exists",
                )
            return
        if body.operation == "hard_delete":
            self._hard_delete_project_budget_tab(project_uid=project_uid)
            return
        if body.operation == "rename":
            new_project_uid = str(body.payload.get("new_project_id") or "").strip()
            if not new_project_uid:
                raise MutationRejected(
                    400,
                    "new_project_id_required",
                    "new_project_id is required",
                )
            if new_project_uid == project_uid:
                raise MutationRejected(
                    400,
                    "invalid_target_project",
                    "target project must differ from the source project",
                )
            if not _user_can_edit_project(user, new_project_uid):
                raise MutationRejected(
                    403,
                    "project_access_denied",
                    "user cannot edit the requested target project",
                )
            if self.projects.get_project(new_project_uid) is None:
                raise MutationRejected(
                    404,
                    "entity_not_found",
                    "target project row no longer exists",
                )
            self._rename_project_budget_tab(
                project_uid=project_uid,
                new_project_uid=new_project_uid,
                new_alias=body.payload.get("new_alias"),
            )
            return
        version = body.payload.get("version")
        if not isinstance(version, dict):
            raise MutationRejected(
                400,
                "version_payload_required",
                "version payload is required",
            )
        version_id = str(version.get("version_id") or "").strip()
        if not version_id:
            raise MutationRejected(400, "version_id_required", "version_id is required")
        self._upsert_project_budget_version_row(project_uid=project_uid, version=version)

    def _set_current_project_budget_version_row(
        self,
        *,
        project_uid: str,
        version_id: str,
    ) -> bool:
        clean_project_uid = str(project_uid or "").strip()
        clean_version_id = str(version_id or "").strip()
        if not clean_project_uid or not clean_version_id:
            return False
        now = _sqlite_now()
        target = self.db.fetchone(
            """
            SELECT version_id
            FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=? AND version_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, clean_project_uid, clean_version_id),
        )
        if target is None:
            return False
        self.db.execute(
            """
            UPDATE cloud_project_budget_versions
            SET is_current=0, updated_at=?, revision=revision+1
            WHERE org_id=? AND project_id=? AND is_current=1
            """,
            (now, self.org_id, clean_project_uid),
        )
        self.db.execute(
            """
            UPDATE cloud_project_budget_versions
            SET is_current=1, updated_at=?, revision=revision+1
            WHERE org_id=? AND project_id=? AND version_id=? AND COALESCE(is_deleted,0)=0
            """,
            (now, self.org_id, clean_project_uid, clean_version_id),
        )
        return True

    def _set_project_budget_tab_deleted_state(
        self,
        *,
        project_uid: str,
        is_deleted: bool,
    ) -> bool:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            return False
        current_deleted = 0 if is_deleted else 1
        target = self.db.fetchone(
            """
            SELECT project_id
            FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=?
            """,
            (self.org_id, clean_project_uid, current_deleted),
        )
        if target is None:
            return False
        now = _sqlite_now()
        deleted_at = now if is_deleted else None
        self.db.execute(
            """
            UPDATE cloud_project_budget_tabs
            SET is_deleted=?, deleted_at=?, updated_at=?, revision=revision+1
            WHERE org_id=? AND project_id=?
            """,
            (
                1 if is_deleted else 0,
                deleted_at,
                now,
                self.org_id,
                clean_project_uid,
            ),
        )
        return True

    def _update_current_project_budget_version_row(
        self,
        *,
        project_uid: str,
        payload: Mapping[str, Any],
    ) -> bool:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            return False
        row = self.db.fetchone(
            """
            SELECT version_id
            FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=? AND is_current=1 AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, clean_project_uid),
        )
        if row is None:
            return False
        clean_version_id = str(row["version_id"] or "").strip()
        if not clean_version_id:
            return False
        now = _sqlite_now()
        sets = ["updated_at=?", "revision=revision+1"]
        params: list[Any] = [now]
        if "snapshot" in payload:
            sets.append("snapshot_json=?")
            params.append(_json(payload.get("snapshot")))
        if "recognized" in payload:
            sets.append("recognized_json=?")
            params.append(_json(payload.get("recognized")))
        if "column_label_map" in payload:
            sets.append("column_label_map_json=?")
            params.append(_json(payload.get("column_label_map")))
        if "summary_row_index" in payload:
            sets.append("summary_row_index=?")
            params.append(int(payload.get("summary_row_index") or 0))
        if "summary_row_manual" in payload:
            sets.append("summary_row_manual=?")
            params.append(int(bool(payload.get("summary_row_manual"))))
        if "budget_amount" in payload:
            sets.append("budget_amount=?")
            params.append(payload.get("budget_amount"))
        if payload.get("header_row_number") is not None:
            sets.append("header_row_number=?")
            params.append(int(payload.get("header_row_number") or 0))
        params.extend([self.org_id, clean_project_uid, clean_version_id])
        self.db.execute(
            f"""
            UPDATE cloud_project_budget_versions
            SET {", ".join(sets)}
            WHERE org_id=? AND project_id=? AND version_id=? AND COALESCE(is_deleted,0)=0
            """,
            params,
        )
        return True

    def _hard_delete_project_budget_tab(self, *, project_uid: str) -> None:
        clean_project_uid = str(project_uid or "").strip()
        if not clean_project_uid:
            return
        now = _sqlite_now()
        versions = self.db.fetchall(
            """
            SELECT version_id, revision
            FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, clean_project_uid),
        )
        tab = self.db.fetchone(
            """
            SELECT revision
            FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, clean_project_uid),
        )
        budget_rows = self.db.fetchall(
            """
            SELECT id, revision
            FROM cloud_budget_rows
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, clean_project_uid),
        )
        self.db.execute(
            """
            DELETE FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_project_uid),
        )
        self.db.execute(
            """
            DELETE FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_project_uid),
        )
        self.db.execute(
            """
            DELETE FROM cloud_budget_rows
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_project_uid),
        )
        for row in versions:
            self.db.execute(
                """
                INSERT INTO cloud_project_budget_versions(
                    org_id,
                    project_id,
                    version_id,
                    updated_at,
                    revision,
                    is_deleted
                ) VALUES(?,?,?,?,?,1)
                """,
                (
                    self.org_id,
                    clean_project_uid,
                    str(row["version_id"] or "").strip(),
                    now,
                    int(row["revision"] or 0) + 1,
                ),
            )
        if tab is not None:
            self.db.execute(
                """
                INSERT INTO cloud_project_budget_tabs(
                    org_id,
                    project_id,
                    updated_at,
                    revision,
                    is_deleted
                ) VALUES(?,?,?,?,1)
                """,
                (
                    self.org_id,
                    clean_project_uid,
                    now,
                    int(tab["revision"] or 0) + 1,
                ),
            )
        for row in budget_rows:
            self.db.execute(
                """
                INSERT INTO cloud_budget_rows(
                    id,
                    org_id,
                    project_id,
                    scope_cost_code,
                    updated_at,
                    revision,
                    is_deleted
                ) VALUES(?,?,?,'',?,?,1)
                """,
                (
                    str(row["id"] or "").strip(),
                    self.org_id,
                    clean_project_uid,
                    now,
                    int(row["revision"] or 0) + 1,
                ),
            )

    def _rename_project_budget_tab(
        self,
        *,
        project_uid: str,
        new_project_uid: str,
        new_alias: Any,
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        clean_new_project_uid = str(new_project_uid or "").strip()
        if not clean_project_uid or not clean_new_project_uid:
            raise MutationRejected(400, "project_id_required", "project ids are required")
        if clean_project_uid == clean_new_project_uid:
            raise MutationRejected(
                400,
                "invalid_target_project",
                "target project must differ from the source project",
            )
        target_exists = self.db.fetchone(
            """
            SELECT 1
            FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=?
            LIMIT 1
            """,
            (self.org_id, clean_new_project_uid),
        )
        if target_exists is not None:
            raise MutationRejected(
                409,
                "budget_target_not_empty",
                "target project already has budget data",
            )
        now = _sqlite_now()
        old_versions = self.db.fetchall(
            """
            SELECT version_id, revision
            FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_project_uid),
        )
        old_tab = self.db.fetchone(
            """
            SELECT revision
            FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_project_uid),
        )
        if not old_versions or old_tab is None:
            raise MutationRejected(
                404,
                "entity_not_found",
                "budget tab row no longer exists",
            )
        leftover_tab = self.db.fetchone(
            """
            SELECT revision
            FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_new_project_uid),
        )
        moved_tab_revision = (
            max(
                int(old_tab["revision"] or 0),
                int(leftover_tab["revision"] or 0) if leftover_tab is not None else 0,
            )
            + 1
        )
        self.db.execute(
            """
            DELETE FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_new_project_uid),
        )
        self.db.execute(
            """
            UPDATE cloud_project_budget_versions
            SET project_id=?, updated_at=?
            WHERE org_id=? AND project_id=?
            """,
            (clean_new_project_uid, now, self.org_id, clean_project_uid),
        )
        self.db.execute(
            """
            UPDATE cloud_project_budget_tabs
            SET project_id=?, tab_alias=?, is_deleted=0, deleted_at=NULL, updated_at=?, revision=?
            WHERE org_id=? AND project_id=?
            """,
            (
                clean_new_project_uid,
                str(new_alias or "").strip(),
                now,
                moved_tab_revision,
                self.org_id,
                clean_project_uid,
            ),
        )
        self.db.execute(
            """
            UPDATE cloud_budget_rows
            SET project_id=?, updated_at=?, revision=revision+1
            WHERE org_id=? AND project_id=?
            """,
            (clean_new_project_uid, now, self.org_id, clean_project_uid),
        )
        for row in old_versions:
            self.db.execute(
                """
                INSERT INTO cloud_project_budget_versions(
                    org_id,
                    project_id,
                    version_id,
                    updated_at,
                    revision,
                    is_deleted
                ) VALUES(?,?,?,?,?,1)
                """,
                (
                    self.org_id,
                    clean_project_uid,
                    str(row["version_id"] or "").strip(),
                    now,
                    int(row["revision"] or 0) + 1,
                ),
            )
        self.db.execute(
            """
            INSERT INTO cloud_project_budget_tabs(
                org_id,
                project_id,
                updated_at,
                revision,
                is_deleted
            ) VALUES(?,?,?,?,1)
            """,
            (
                self.org_id,
                clean_project_uid,
                now,
                int(old_tab["revision"] or 0) + 1,
            ),
        )

    def _apply_custom_cell_value(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        entity_id = str(body.entity_id or "").strip()
        view_key = str(body.payload.get("view_key") or "").strip()
        row_key = str(body.payload.get("row_key") or "").strip()
        column_key = str(body.payload.get("column_key") or "").strip()
        if entity_id:
            parts = entity_id.split(":", 2)
            if len(parts) == 3:
                view_key = view_key or str(parts[0] or "").strip()
                row_key = row_key or str(parts[1] or "").strip()
                column_key = column_key or str(parts[2] or "").strip()
        if view_key not in {"project_info", "cost_summary"}:
            raise MutationRejected(
                400,
                "unsupported_view",
                f"unsupported custom cell view: {view_key}",
            )
        if not row_key:
            raise MutationRejected(400, "row_key_required", "row_key is required")
        if not column_key:
            raise MutationRejected(400, "column_key_required", "column_key is required")
        if not column_key.startswith("custom_"):
            raise MutationRejected(
                400,
                "unsupported_field",
                f"unsupported custom cell column: {column_key}",
            )
        project_uid = str(body.payload.get("project_id") or "").strip() or row_key
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        if self.projects.get_project(project_uid) is None:
            raise MutationRejected(404, "entity_not_found", "project row no longer exists")
        column = self.db.fetchone(
            """
            SELECT column_key
            FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? AND column_key=? AND is_deleted=0
            """,
            (self.org_id, view_key, column_key),
        )
        if column is None:
            raise MutationRejected(
                404,
                "column_not_found",
                f"custom column {column_key} is unavailable for {view_key}",
            )
        self._set_custom_cell_value_row(
            view_key=view_key,
            row_key=row_key,
            column_key=column_key,
            value=body.payload.get("new_value"),
            project_uid=project_uid,
            source_window=body.payload.get("source_window"),
        )

    def _apply_custom_column(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        if not _user_can_edit_global_master(user):
            raise MutationRejected(
                403,
                "custom_column_access_denied",
                "user cannot manage custom column definitions",
            )
        entity_id = str(body.entity_id or "").strip()
        view_key = str(body.payload.get("view_key") or "").strip()
        column_key = str(body.payload.get("column_key") or "").strip()
        if entity_id:
            view_part, _, column_part = entity_id.partition(":")
            view_key = view_key or str(view_part or "").strip()
            column_key = column_key or str(column_part or "").strip()
        if view_key not in {"project_info", "cost_summary"}:
            raise MutationRejected(
                400,
                "unsupported_view",
                f"unsupported custom column view: {view_key}",
            )
        if not column_key:
            raise MutationRejected(400, "column_key_required", "column_key is required")
        if not column_key.startswith("custom_"):
            raise MutationRejected(
                400,
                "unsupported_field",
                f"unsupported custom column key: {column_key}",
            )
        if column_key in fixed_columns_for_view(view_key):
            raise MutationRejected(
                400,
                "fixed_column",
                f"{column_key} is a fixed column and cannot be edited",
            )
        if bool(body.payload.get("is_deleted")):
            self._soft_delete_custom_column_row(view_key=view_key, column_key=column_key)
            return
        self._upsert_custom_column_row(
            view_key=view_key,
            column_key=column_key,
            label=body.payload.get("label"),
            value_type=body.payload.get("value_type"),
            order_index=body.payload.get("order_index"),
            created_by=body.payload.get("created_by") or user.user_id,
        )

    def _apply_contract_row_override(
        self, body: MutationDryRunRequest, *, user: UserContext
    ) -> None:
        row_id = str(body.payload.get("row_id") or body.entity_id or "").strip()
        if not row_id:
            raise MutationRejected(400, "row_id_required", "row_id is required")
        project_uid = str(body.payload.get("project_id") or "").strip()
        if not project_uid:
            raise MutationRejected(400, "project_id_required", "project_id is required")
        if not _user_can_edit_project(user, project_uid):
            raise MutationRejected(
                403,
                "project_access_denied",
                "user cannot edit the requested project",
            )
        if self.projects.get_project(project_uid) is None:
            raise MutationRejected(404, "entity_not_found", "project row no longer exists")
        raw_contract_ids = body.payload.get("contract_ids")
        if raw_contract_ids is None:
            contract_ids: list[str] = []
        elif isinstance(raw_contract_ids, list):
            contract_ids = [str(item).strip() for item in raw_contract_ids if str(item).strip()]
        else:
            raise MutationRejected(
                400,
                "contract_ids_invalid",
                "contract_ids must be a list of contract ids",
            )
        if contract_ids:
            placeholders = ",".join("?" for _ in contract_ids)
            params = [self.org_id, *contract_ids]
            rows = self.db.fetchall(
                f"""
                SELECT id
                FROM cloud_contract_ledger
                WHERE org_id=? AND COALESCE(is_deleted,0)=0 AND id IN ({placeholders})
                """,
                tuple(params),
            )
            existing_ids = {str(row["id"] or "").strip() for row in rows}
            missing = [item for item in contract_ids if item not in existing_ids]
            if missing:
                raise MutationRejected(
                    404,
                    "contract_not_found",
                    f"contract row no longer exists: {missing[0]}",
                )
        self._set_contract_row_override_row(
            row_id=row_id,
            project_uid=project_uid,
            contract_ids=contract_ids,
            source_window=body.payload.get("source_window"),
        )

    def _apply_off_process_cost(self, body: MutationDryRunRequest, *, user: UserContext) -> None:
        if not _user_can_edit_global_master(user):
            raise MutationRejected(
                403,
                "off_process_cost_access_denied",
                "user cannot edit off-process cost rows",
            )
        row_id = str(
            body.payload.get("row_id") or body.payload.get("off_process_id") or body.entity_id or ""
        ).strip()
        if not row_id:
            raise MutationRejected(400, "row_id_required", "row_id is required")
        if bool(body.payload.get("is_deleted")):
            self._soft_delete_off_process_cost_row(row_id=row_id)
            return
        self._set_off_process_cost_row(
            row_id=row_id,
            project_id=body.payload.get("project_id"),
            project_name=body.payload.get("project_name"),
            cost_code=body.payload.get("cost_code"),
            amount=body.payload.get("amount"),
            cost_item=body.payload.get("cost_item"),
            cost_desc=body.payload.get("cost_desc"),
            vendor_id=body.payload.get("vendor_id"),
            payee=body.payload.get("payee"),
            pay_date=body.payload.get("pay_date"),
            include_in_dynamic=body.payload.get("include_in_dynamic"),
            source_window=body.payload.get("source_window"),
        )

    def _upsert_project_budget_version_row(
        self,
        *,
        project_uid: str,
        version: dict[str, Any],
    ) -> None:
        clean_project_uid = str(project_uid or "").strip()
        now = _sqlite_now()
        snap_json = json.dumps(version.get("snapshot") or {}, ensure_ascii=False, sort_keys=True)
        clm_json = json.dumps(
            version.get("column_label_map") or {},
            ensure_ascii=False,
            sort_keys=True,
        )
        content_hash = hashlib.sha256(
            f"{snap_json}|{clm_json}|{version.get('summary_row_index')}".encode()
        ).hexdigest()
        current = self.db.fetchone(
            """
            SELECT version_id, raw_json
            FROM cloud_project_budget_versions
            WHERE org_id=? AND project_id=? AND is_current=1 AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, clean_project_uid),
        )
        if current is not None:
            try:
                current_meta = json.loads(current["raw_json"] or "{}")
            except (TypeError, ValueError):
                current_meta = {}
            if isinstance(current_meta, dict) and current_meta.get("content_hash") == content_hash:
                return

        self.db.execute(
            """
            UPDATE cloud_project_budget_versions
            SET is_current=0, updated_at=?
            WHERE org_id=? AND project_id=? AND is_current=1
            """,
            (now, self.org_id, clean_project_uid),
        )
        self.db.execute(
            """
            INSERT INTO cloud_project_budget_versions(
                org_id, project_id, version_id, imported_at, imported_by, budget_amount,
                source_file_name, source_sheet_name, header_row_number, summary_row_index,
                summary_row_manual,
                original_columns_json, snapshot_json, column_label_map_json, recognized_json,
                is_current, created_at, updated_at, revision, is_deleted, deleted_at, raw_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,1,0,NULL,?)
            """,
            (
                self.org_id,
                clean_project_uid,
                str(version["version_id"]),
                str(version.get("imported_at") or now),
                str(version.get("imported_by") or ""),
                version.get("budget_amount"),
                str(version.get("source_file_name") or ""),
                str(version.get("source_sheet_name") or ""),
                int(version.get("header_row_number") or 0),
                int(version.get("summary_row_index", -1)),
                int(bool(version.get("summary_row_manual", 0))),
                json.dumps(version.get("original_columns") or [], ensure_ascii=False),
                json.dumps(version.get("snapshot") or [], ensure_ascii=False),
                json.dumps(version.get("column_label_map") or {}, ensure_ascii=False),
                json.dumps(version.get("recognized") or {}, ensure_ascii=False),
                now,
                now,
                json.dumps({"content_hash": content_hash}, ensure_ascii=False),
            ),
        )
        existing_tab = self.db.fetchone(
            """
            SELECT project_id
            FROM cloud_project_budget_tabs
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, clean_project_uid),
        )
        tab_alias = version.get("tab_alias")
        if existing_tab is None:
            row = self.db.fetchone(
                """
                SELECT COALESCE(MAX(tab_order),-1)+1 AS nxt
                FROM cloud_project_budget_tabs
                WHERE org_id=?
                """,
                (self.org_id,),
            )
            self.db.execute(
                """
                INSERT INTO cloud_project_budget_tabs(
                    org_id, project_id, tab_alias, tab_order, is_deleted, created_at, updated_at, revision
                ) VALUES(?,?,?,?,0,?,?,1)
                """,
                (
                    self.org_id,
                    clean_project_uid,
                    str(tab_alias or ""),
                    int(row["nxt"] if row is not None else 0),
                    now,
                    now,
                ),
            )
            return
        self.db.execute(
            """
            UPDATE cloud_project_budget_tabs
            SET is_deleted=0, deleted_at=NULL, updated_at=?, revision=revision+1
            WHERE org_id=? AND project_id=?
            """,
            (now, self.org_id, clean_project_uid),
        )
        if tab_alias is not None:
            self.db.execute(
                """
                UPDATE cloud_project_budget_tabs
                SET tab_alias=?
                WHERE org_id=? AND project_id=?
                """,
                (str(tab_alias), self.org_id, clean_project_uid),
            )

    def _replace_source_transactions(
        self,
        conn,
        source_key: str,
        rows: list[dict[str, Any]],
        *,
        source_batch_id: str,
        source_kind: str,
        source_detail: str,
        rows_skipped: int,
        imported_at: float,
        operation_id: str,
        diagnostics_id: str,
        import_mode: str,
    ) -> int:
        clean_source_key = str(source_key or "").strip()
        placeholders = ",".join("?" for _ in SOURCE_TRANSACTION_COLUMNS)
        columns_sql = ",".join(SOURCE_TRANSACTION_COLUMNS)
        sql = f"INSERT OR REPLACE INTO source_transactions({columns_sql}) VALUES({placeholders})"
        all_values = []
        for row in rows:
            record_key = str(row.get("record_key") or "").strip()
            if not record_key:
                continue
            normalized = {name: row.get(name) for name in SOURCE_TRANSACTION_COLUMNS}
            normalized.update(
                {
                    "source_key": clean_source_key,
                    "record_key": record_key,
                    "updated_at": _flow_float(row.get("updated_at"), imported_at),
                    "imported_at": _flow_float(row.get("imported_at"), imported_at),
                    "source_artifact_path": str(
                        row.get("source_artifact_path") or source_detail or clean_source_key
                    ),
                    "source_row": _flow_int(row.get("source_row")),
                    "raw_json": _flow_raw_json_text(row.get("raw_json"), row),
                    "source_batch_id": source_batch_id,
                }
            )
            all_values.append(
                [_flow_value(name, normalized.get(name)) for name in SOURCE_TRANSACTION_COLUMNS]
            )
        if import_mode == "snapshot":
            conn.execute("DELETE FROM source_transactions WHERE source_key=?", (clean_source_key,))
        if all_values:
            conn.executemany(sql, all_values)
        conn.execute(
            """
            INSERT OR REPLACE INTO source_import_batches(
                source_batch_id,
                source_key,
                source_kind,
                source_detail,
                rows_imported,
                rows_skipped,
                imported_at,
                raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_batch_id,
                clean_source_key,
                source_kind,
                source_detail,
                len(all_values),
                rows_skipped,
                imported_at,
                json.dumps(
                    {"operation_id": operation_id, "diagnostics_id": diagnostics_id},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            ),
        )
        return len(all_values)

    def _create_vendor(
        self,
        *,
        field_key: str,
        new_value: str,
        body: MutationDryRunRequest,
        vendor_uid: str = "",
    ) -> None:
        if field_key == "vendor_id":
            if not new_value:
                return
            if any(item.vendor_number == new_value for item in self.vendors.list_vendors()):
                raise MutationRejected(
                    409,
                    "duplicate_vendor_number",
                    f"Vendor number {new_value} already exists.",
                )
            self._create_vendor_row(
                vendor_uid=vendor_uid,
                vendor_number=new_value,
                vendor_name="",
            )
            return
        if not new_value:
            return
        if any(item.vendor_name == new_value for item in self.vendors.list_vendors()):
            raise MutationRejected(
                409,
                "duplicate_vendor_name",
                f"Vendor name {new_value} already exists.",
            )
        vendor_number = str(body.payload.get("vendor_number") or "").strip()
        self._create_vendor_row(
            vendor_uid=vendor_uid,
            vendor_number=vendor_number,
            vendor_name=new_value,
        )

    def _insert_mutation_metadata(
        self,
        *,
        body: MutationDryRunRequest,
        user: UserContext,
        impact: ImpactRule,
        entity_key: str,
        guard_revisions: Mapping[str, int] | None,
        audit_id: str,
        operation_id: str,
        diagnostics_id: str,
        revision: int,
        revision_updates: Mapping[str, int] | None = None,
        source_detail: str = "",
        rows_imported: int = 0,
        rows_skipped: int = 0,
    ) -> list[QueuedJob]:
        created_at = _utc_now()
        clean_guard_revisions = {
            str(key or "").strip(): int(value)
            for key, value in (guard_revisions or {}).items()
            if str(key or "").strip()
        }
        clean_revision_updates = {
            str(key or "").strip(): int(value)
            for key, value in (revision_updates or {entity_key: revision}).items()
            if str(key or "").strip()
        }
        if entity_key not in clean_revision_updates:
            clean_revision_updates[entity_key] = int(revision)
        for revision_key, next_revision in sorted(clean_revision_updates.items()):
            self.db.execute(
                """
                INSERT INTO business_revisions(entity_key, revision, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(entity_key) DO UPDATE SET
                    revision=excluded.revision,
                    updated_at=excluded.updated_at
                """,
                (revision_key, next_revision, created_at),
            )
        self.db.execute(
            """
            INSERT INTO business_mutations(
                audit_id,
                operation_id,
                diagnostics_id,
                user_id,
                entity_key,
                client_mutation_id,
                actor_session_id,
                idempotency_key,
                operation,
                entity_type,
                entity_id,
                base_revision,
                revision,
                guard_revisions_json,
                payload_json,
                impact_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                operation_id,
                diagnostics_id,
                user.user_id,
                entity_key,
                str(body.client_mutation_id or "").strip(),
                str(body.actor_session_id or "").strip(),
                str(body.idempotency_key or body.client_mutation_id or "").strip(),
                body.operation,
                body.entity_type,
                body.entity_id or "",
                body.base_revision,
                revision,
                _json(clean_guard_revisions),
                _json(body.payload),
                _json(impact.model_dump()),
                created_at,
            ),
        )
        queued_jobs: list[QueuedJob] = []
        project_ids = list(_job_project_ids(body))
        source_key, source_batch_id = _job_source_scope(body)
        for job_type in impact.compute_jobs:
            job = QueuedJob(
                job_id=uuid.uuid4().hex,
                job_type=job_type,
                cache_scopes=list(impact.cache_scopes),
                project_ids=project_ids,
                source_key=source_key,
                source_batch_id=source_batch_id,
            )
            queued_jobs.append(job)
            self.db.execute(
                """
                INSERT INTO business_compute_jobs(
                    job_id,
                    audit_id,
                    operation_id,
                    diagnostics_id,
                    job_type,
                    cache_scopes_json,
                    project_ids_json,
                    source_key,
                    source_batch_id,
                    source_detail,
                    rows_imported,
                    rows_skipped,
                    status,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_id,
                    audit_id,
                    operation_id,
                    diagnostics_id,
                    job.job_type,
                    _json(job.cache_scopes),
                    _json(job.project_ids),
                    job.source_key,
                    job.source_batch_id,
                    str(source_detail or "").strip(),
                    max(0, int(rows_imported or 0)),
                    max(0, int(rows_skipped or 0)),
                    job.status,
                    created_at,
                ),
            )
        return queued_jobs

    def _mutation_by_idempotency_key(self, idempotency_key: str):
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            return None
        return self.db.fetchone(
            """
            SELECT *
            FROM business_mutations
            WHERE idempotency_key=?
            """,
            (clean_key,),
        )

    def _mutation_response_from_row(self, row) -> MutationCommitResponse:
        audit_id = str(row["audit_id"] or "")
        job_rows = self.db.fetchall(
            """
            SELECT *
            FROM business_compute_jobs
            WHERE audit_id=?
            ORDER BY created_at, job_id
            """,
            (audit_id,),
        )
        return MutationCommitResponse(
            revision=int(row["revision"] or 0),
            audit_id=audit_id,
            operation_id=str(row["operation_id"] or ""),
            diagnostics_id=str(row["diagnostics_id"] or ""),
            impacted=ImpactRule(**_json_loads(row["impact_json"], default={})),
            queued_jobs=[
                QueuedJob(
                    job_id=str(job["job_id"] or ""),
                    job_type=str(job["job_type"] or ""),
                    status=str(job["status"] or "queued"),  # type: ignore[arg-type]
                    cache_scopes=_json_loads(job["cache_scopes_json"], default=[]),
                    project_ids=_json_loads(job["project_ids_json"], default=[]),
                    source_key=str(job["source_key"] or ""),
                    source_batch_id=str(job["source_batch_id"] or ""),
                )
                for job in job_rows
            ],
        )

    def _source_import_response_from_row(self, row) -> SourceImportResponse:
        audit_id = str(row["audit_id"] or "")
        payload = _json_loads(row["payload_json"], default={})
        impact = ImpactRule(**_json_loads(row["impact_json"], default={}))
        source_kind = str(row["entity_type"] or "")
        source_key = str(row["entity_id"] or "")
        source_batch_id = str(payload.get("source_batch_id") or "")
        job_rows = self.db.fetchall(
            """
            SELECT *
            FROM business_compute_jobs
            WHERE audit_id=?
            ORDER BY created_at, job_id
            """,
            (audit_id,),
        )
        rows_imported = 0
        rows_skipped = max(0, int(payload.get("rows_skipped") or 0))
        if job_rows:
            rows_imported = max(int(job["rows_imported"] or 0) for job in job_rows)
            rows_skipped = max(int(job["rows_skipped"] or 0) for job in job_rows)
        source_meta_row = self.db.fetchone(
            """
            SELECT source_key, updated_at, status, detail, excel_path
            FROM data_source_meta
            WHERE source_key=?
            """,
            (source_key,),
        )
        source_meta = (
            SourceMetaRecord(
                source_key=str(source_meta_row["source_key"] or ""),
                updated_at=float(source_meta_row["updated_at"] or 0.0),
                status=str(source_meta_row["status"] or ""),
                detail=str(source_meta_row["detail"] or ""),
                excel_path=str(source_meta_row["excel_path"] or ""),
            )
            if source_meta_row is not None
            else _source_meta_record(
                source_key=source_key,
                source_detail=str(payload.get("source_detail") or ""),
                rows_imported=rows_imported,
                updated_at=0.0,
                source_kind=source_kind,
            )
        )
        return SourceImportResponse(
            revision=int(row["revision"] or 0),
            source_kind=source_kind,  # type: ignore[arg-type]
            source_key=source_key,
            source_batch_id=source_batch_id,
            rows_imported=rows_imported,
            rows_skipped=rows_skipped,
            source_meta=source_meta,
            operation_id=str(row["operation_id"] or ""),
            diagnostics_id=str(row["diagnostics_id"] or ""),
            impacted=impact,
            queued_jobs=[
                QueuedJob(
                    job_id=str(job["job_id"] or ""),
                    job_type=str(job["job_type"] or ""),
                    status=str(job["status"] or "queued"),  # type: ignore[arg-type]
                    cache_scopes=_json_loads(job["cache_scopes_json"], default=[]),
                    project_ids=_json_loads(job["project_ids_json"], default=[]),
                    source_key=str(job["source_key"] or ""),
                    source_batch_id=str(job["source_batch_id"] or ""),
                )
                for job in job_rows
            ],
        )

    def _revision(self, entity_key: str) -> int:
        row = self.db.fetchone(
            "SELECT revision FROM business_revisions WHERE entity_key=?",
            (entity_key,),
        )
        return int(row["revision"]) if row is not None else 0

    def _report_row(self, report_id: str):
        return self.db.fetchone(
            """
            SELECT *
            FROM business_report_snapshots
            WHERE report_id=?
            """,
            (str(report_id or "").strip(),),
        )

    def _report_by_idempotency_key(self, idempotency_key: str):
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            return None
        return self.db.fetchone(
            """
            SELECT *
            FROM business_report_snapshots
            WHERE idempotency_key=?
            """,
            (clean_key,),
        )

    def _rename_project_row(self, *, project_uid: str, project_name: str) -> None:
        now = _sqlite_now()
        row = self.db.fetchone(
            """
            SELECT project_number, raw_json
            FROM cloud_project_master
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, project_uid),
        )
        if row is None:
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        project_number = str(row["project_number"] or project_uid).strip()
        payload = _json_dict(row["raw_json"])
        payload["project_id"] = str(project_uid or "").strip()
        payload["project_number"] = project_number
        payload["project_name"] = str(project_name or "").strip()
        self.db.execute(
            """
            UPDATE cloud_project_master
            SET project_name=?, raw_json=?, updated_at=?, revision=revision+1,
                is_deleted=0, deleted_at=NULL
            WHERE org_id=? AND project_id=?
            """,
            (str(project_name or "").strip(), _json(payload), now, self.org_id, project_uid),
        )

    def _create_project_row(
        self, *, project_uid: str, project_number: str, project_name: str
    ) -> None:
        now = _sqlite_now()
        payload = {
            "project_id": project_uid,
            "project_number": project_number,
            "project_name": project_name,
            "parent_id": "",
        }
        self.db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_number, project_name, raw_json, source,
                created_at, updated_at, revision, is_deleted, deleted_at
            ) VALUES(?,?,?,?,?,?,?,?,1,0,NULL)
            """,
            (
                self.org_id,
                project_uid,
                project_number,
                project_name,
                _json(payload),
                "manual",
                now,
                now,
            ),
        )

    def _soft_delete_project_row(self, *, project_uid: str) -> None:
        now = _sqlite_now()
        self.db.execute(
            """
            UPDATE cloud_project_master
            SET is_deleted=1, deleted_at=?, updated_at=?, revision=revision+1
            WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0
            """,
            (now, now, self.org_id, project_uid),
        )

    def _set_project_number_row(self, *, project_uid: str, project_number: str) -> None:
        now = _sqlite_now()
        row = self.db.fetchone(
            """
            SELECT project_name, raw_json
            FROM cloud_project_master
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, project_uid),
        )
        if row is None:
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        payload = _json_dict(row["raw_json"])
        payload["project_id"] = str(project_uid or "").strip()
        payload["project_number"] = str(project_number or "").strip()
        payload["project_name"] = str(row["project_name"] or "")
        self.db.execute(
            """
            UPDATE cloud_project_master
            SET project_number=?, raw_json=?, updated_at=?, revision=revision+1,
                is_deleted=0, deleted_at=NULL
            WHERE org_id=? AND project_id=?
            """,
            (
                str(project_number or "").strip(),
                _json(payload),
                now,
                self.org_id,
                project_uid,
            ),
        )

    def _set_project_sub_row_row(self, *, project_uid: str, is_sub_row: bool) -> None:
        now = _sqlite_now()
        row = self.db.fetchone(
            """
            SELECT project_number, project_name, raw_json
            FROM cloud_project_master
            WHERE org_id=? AND project_id=?
            """,
            (self.org_id, project_uid),
        )
        if row is None:
            raise MutationRejected(404, "entity_not_found", "project master row no longer exists")
        project_number = str(row["project_number"] or project_uid).strip()
        project_name = str(row["project_name"] or "")
        payload = _json_dict(row["raw_json"])
        payload["project_id"] = str(project_uid or "").strip()
        payload["project_number"] = project_number
        payload["project_name"] = project_name
        payload["is_sub_row"] = bool(is_sub_row)
        if (
            not str(payload.get("parent_id") or "").strip()
            or payload.get("parent_id") == "__child__"
        ):
            payload.pop("parent_id", None)
        self.db.execute(
            """
            UPDATE cloud_project_master
            SET raw_json=?, updated_at=?, revision=revision+1,
                is_deleted=0, deleted_at=NULL
            WHERE org_id=? AND project_id=?
            """,
            (_json(payload), now, self.org_id, project_uid),
        )

    def _set_project_profile_field_row(
        self, *, project_uid: str, field_key: str, value: Any
    ) -> None:
        now = _sqlite_now()
        if field_key == "area_type":
            value = _normalize_area_type(value)
        self.db.execute(
            f"""
            INSERT INTO cloud_project_profile(
                org_id,
                project_id,
                {field_key},
                created_at,
                updated_at,
                is_deleted,
                deleted_at
            ) VALUES(?,?,?,?,?,0,NULL)
            ON CONFLICT(org_id, project_id) DO UPDATE SET
                {field_key}=excluded.{field_key},
                updated_at=excluded.updated_at,
                revision=cloud_project_profile.revision + 1,
                is_deleted=0,
                deleted_at=NULL
            """,
            (
                self.org_id,
                project_uid,
                value,
                now,
                now,
            ),
        )

    def _set_project_cost_override_row(
        self,
        *,
        project_uid: str,
        field_key: str,
        value: Any,
        default_value_at_edit: Any,
        reason: Any,
    ) -> None:
        now = _sqlite_now()
        payload = {
            "project_id": str(project_uid or "").strip(),
            "field_key": str(field_key or "").strip(),
            "override_value": _stringify(value),
            "default_value_at_edit": _stringify(default_value_at_edit),
            "reason": _stringify(reason),
        }
        self.db.execute(
            """
            INSERT INTO cloud_project_cost_overrides(
                org_id,
                project_id,
                field_key,
                override_value,
                default_value_at_edit,
                reason,
                created_at,
                updated_at,
                is_deleted,
                deleted_at,
                raw_json
            ) VALUES(?,?,?,?,?,?,?,?,0,NULL,?)
            ON CONFLICT(org_id, project_id, field_key) DO UPDATE SET
                override_value=excluded.override_value,
                default_value_at_edit=excluded.default_value_at_edit,
                reason=excluded.reason,
                updated_at=excluded.updated_at,
                revision=cloud_project_cost_overrides.revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                raw_json=excluded.raw_json
            """,
            (
                self.org_id,
                project_uid,
                str(field_key or "").strip(),
                _stringify(value),
                _stringify(default_value_at_edit),
                _stringify(reason),
                now,
                now,
                _json(payload),
            ),
        )

    def _set_cost_code_override_row(
        self,
        *,
        project_uid: str,
        cost_code: str,
        field_key: str,
        cost_code_level: int,
        value: str,
        default_value_at_edit: Any,
        reason: Any,
        actor_id: str,
    ) -> None:
        now = _sqlite_now()
        is_deleted = int(not value.strip())
        deleted_at = now if is_deleted else None
        payload = {
            "project_id": project_uid,
            "cost_code": cost_code,
            "field_key": field_key,
            "cost_code_level": cost_code_level,
            "value": value,
            "cascaded_codes": [],
            "actor_id": actor_id,
        }
        self.db.execute(
            """
            INSERT INTO cloud_cost_code_overrides(
                org_id,
                project_id,
                cost_code,
                field_key,
                override_value,
                default_value_at_edit,
                reason,
                created_at,
                updated_at,
                revision,
                is_deleted,
                deleted_at,
                raw_json
            ) VALUES(?,?,?,?,?,?,?,?,?,1,?,?,?)
            ON CONFLICT(org_id, project_id, cost_code, field_key) DO UPDATE SET
                override_value=excluded.override_value,
                default_value_at_edit=excluded.default_value_at_edit,
                reason=excluded.reason,
                updated_at=excluded.updated_at,
                revision=cloud_cost_code_overrides.revision + 1,
                is_deleted=excluded.is_deleted,
                deleted_at=excluded.deleted_at,
                raw_json=excluded.raw_json
            """,
            (
                self.org_id,
                project_uid,
                cost_code,
                field_key,
                value,
                _stringify(default_value_at_edit),
                _stringify(reason),
                now,
                now,
                is_deleted,
                deleted_at,
                _json(payload),
            ),
        )

    def _set_custom_cell_value_row(
        self,
        *,
        view_key: str,
        row_key: str,
        column_key: str,
        value: Any,
        project_uid: str,
        source_window: Any,
    ) -> None:
        now = _sqlite_now()
        payload = {
            "view_key": str(view_key or "").strip(),
            "row_key": str(row_key or "").strip(),
            "column_key": str(column_key or "").strip(),
            "project_id": str(project_uid or "").strip(),
            "value": _stringify(value),
            "source_window": str(source_window or view_key or "").strip(),
        }
        self.db.execute(
            """
            INSERT INTO cloud_custom_cell_values(
                org_id,
                view_key,
                row_key,
                column_key,
                value,
                created_at,
                updated_at,
                is_deleted,
                deleted_at,
                raw_json
            ) VALUES(?,?,?,?,?,?,?,0,NULL,?)
            ON CONFLICT(org_id, view_key, row_key, column_key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at,
                revision=cloud_custom_cell_values.revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                raw_json=excluded.raw_json
            """,
            (
                self.org_id,
                str(view_key or "").strip(),
                str(row_key or "").strip(),
                str(column_key or "").strip(),
                _stringify(value),
                now,
                now,
                _json(payload),
            ),
        )

    def _set_contract_row_override_row(
        self,
        *,
        row_id: str,
        project_uid: str,
        contract_ids: list[str],
        source_window: Any,
    ) -> None:
        now = _sqlite_now()
        payload = {
            "row_id": str(row_id or "").strip(),
            "project_id": str(project_uid or "").strip(),
            "contract_ids": [str(item).strip() for item in contract_ids if str(item).strip()],
            "source_window": str(source_window or "flow").strip() or "flow",
        }
        self.db.execute(
            """
            INSERT INTO cloud_contract_row_overrides(
                org_id,
                row_id,
                contract_ids_json,
                created_at,
                updated_at,
                is_deleted,
                deleted_at,
                raw_json
            ) VALUES(?,?,?,?,?,0,NULL,?)
            ON CONFLICT(org_id, row_id) DO UPDATE SET
                contract_ids_json=excluded.contract_ids_json,
                updated_at=excluded.updated_at,
                revision=cloud_contract_row_overrides.revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                raw_json=excluded.raw_json
            """,
            (
                self.org_id,
                str(row_id or "").strip(),
                _json(payload["contract_ids"]),
                now,
                now,
                _json(payload),
            ),
        )

    def _set_off_process_cost_row(
        self,
        *,
        row_id: str,
        project_id: Any,
        project_name: Any,
        cost_code: Any,
        amount: Any,
        cost_item: Any,
        cost_desc: Any,
        vendor_id: Any,
        payee: Any,
        pay_date: Any,
        include_in_dynamic: Any,
        source_window: Any,
    ) -> None:
        from costflow.services import mirror_write
        from costflow.services.off_process_cost import normalised_in_dynamic

        now = _sqlite_now()
        payload = {
            "row_id": str(row_id or "").strip(),
            "project_id": str(project_id or "").strip(),
            "project_name": str(project_name or "").strip(),
            "cost_code": str(cost_code or "").strip(),
            "amount": _stringify(amount),
            "cost_item": str(cost_item or "").strip(),
            "cost_desc": str(cost_desc or "").strip(),
            "vendor_id": str(vendor_id or "").strip(),
            "payee": str(payee or "").strip(),
            "pay_date": str(pay_date or "").strip(),
            "include_in_dynamic": normalised_in_dynamic(include_in_dynamic),
            "source_window": str(source_window or "off_process_cost").strip() or "off_process_cost",
        }
        self.db.execute(
            """
            INSERT INTO cloud_off_process_cost(
                id,
                org_id,
                project_name,
                cost_code,
                amount,
                cost_item,
                cost_desc,
                vendor_id,
                payee,
                pay_date,
                include_in_dynamic,
                project_id,
                created_at,
                updated_at,
                revision,
                is_deleted,
                raw_json,
                content_hash
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                project_name=excluded.project_name,
                cost_code=excluded.cost_code,
                amount=excluded.amount,
                cost_item=excluded.cost_item,
                cost_desc=excluded.cost_desc,
                vendor_id=excluded.vendor_id,
                payee=excluded.payee,
                pay_date=excluded.pay_date,
                include_in_dynamic=excluded.include_in_dynamic,
                project_id=excluded.project_id,
                updated_at=excluded.updated_at,
                revision=cloud_off_process_cost.revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                raw_json=excluded.raw_json,
                content_hash=excluded.content_hash
            """,
            (
                str(row_id or "").strip(),
                self.org_id,
                payload["project_name"],
                payload["cost_code"],
                payload["amount"],
                payload["cost_item"],
                payload["cost_desc"],
                payload["vendor_id"],
                payload["payee"],
                payload["pay_date"],
                payload["include_in_dynamic"],
                payload["project_id"],
                now,
                now,
                1,
                0,
                _json(payload),
                mirror_write.content_hash(payload),
            ),
        )

    def _soft_delete_off_process_cost_row(self, *, row_id: str) -> None:
        now = _sqlite_now()
        existing = self.db.fetchone(
            """
            SELECT id
            FROM cloud_off_process_cost
            WHERE org_id=? AND id=? AND COALESCE(is_deleted,0)=0
            """,
            (self.org_id, str(row_id or "").strip()),
        )
        if existing is None:
            raise MutationRejected(
                404,
                "entity_not_found",
                "off-process cost row no longer exists",
            )
        self.db.execute(
            """
            UPDATE cloud_off_process_cost SET
                updated_at=?,
                revision=revision + 1,
                is_deleted=1,
                deleted_at=?
            WHERE org_id=? AND id=?
            """,
            (
                now,
                now,
                self.org_id,
                str(row_id or "").strip(),
            ),
        )

    def _upsert_custom_column_row(
        self,
        *,
        view_key: str,
        column_key: str,
        label: Any,
        value_type: Any,
        order_index: Any,
        created_by: Any,
    ) -> None:
        now = _sqlite_now()
        existing = self.db.fetchone(
            """
            SELECT label, value_type, order_index, created_by, is_fixed, created_at
            FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? AND column_key=?
            """,
            (self.org_id, view_key, column_key),
        )
        if existing is not None and bool(existing["is_fixed"]):
            raise MutationRejected(
                400,
                "fixed_column",
                f"{column_key} is a fixed column and cannot be edited",
            )
        clean_label = str(
            label or (existing["label"] if existing is not None else "") or ""
        ).strip()
        if not clean_label:
            raise MutationRejected(400, "label_required", "label is required")
        clean_value_type = (
            str(
                value_type or (existing["value_type"] if existing is not None else "") or "text"
            ).strip()
            or "text"
        )
        try:
            clean_order_index = int(
                order_index
                if order_index is not None
                else (existing["order_index"] if existing is not None else 1000) or 1000
            )
        except Exception as exc:
            raise MutationRejected(
                400,
                "invalid_order_index",
                "order_index must be an integer",
            ) from exc
        created_by_value = (
            str(
                (existing["created_by"] if existing is not None else "") or created_by or "system"
            ).strip()
            or "system"
        )
        created_at = (
            str((existing["created_at"] if existing is not None else "") or now).strip() or now
        )
        payload = {
            "view_key": str(view_key or "").strip(),
            "column_key": str(column_key or "").strip(),
            "label": clean_label,
            "value_type": clean_value_type,
            "order_index": clean_order_index,
            "created_by": created_by_value,
            "is_deleted": 0,
        }
        self.db.execute(
            """
            INSERT INTO cloud_custom_columns(
                org_id,
                view_key,
                column_key,
                label,
                value_type,
                order_index,
                created_by,
                is_fixed,
                created_at,
                updated_at,
                is_deleted,
                deleted_at,
                raw_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL,?)
            ON CONFLICT(org_id, view_key, column_key) DO UPDATE SET
                label=excluded.label,
                value_type=excluded.value_type,
                order_index=excluded.order_index,
                updated_at=excluded.updated_at,
                revision=cloud_custom_columns.revision + 1,
                is_deleted=0,
                deleted_at=NULL,
                raw_json=excluded.raw_json
            """,
            (
                self.org_id,
                str(view_key or "").strip(),
                str(column_key or "").strip(),
                clean_label,
                clean_value_type,
                clean_order_index,
                created_by_value,
                0,
                created_at,
                now,
                _json(payload),
            ),
        )

    def _soft_delete_custom_column_row(self, *, view_key: str, column_key: str) -> None:
        now = _sqlite_now()
        existing = self.db.fetchone(
            """
            SELECT label, value_type, order_index, created_by, is_fixed, created_at
            FROM cloud_custom_columns
            WHERE org_id=? AND view_key=? AND column_key=?
            """,
            (self.org_id, view_key, column_key),
        )
        if existing is None:
            raise MutationRejected(404, "column_not_found", "custom column no longer exists")
        if bool(existing["is_fixed"]):
            raise MutationRejected(
                400,
                "fixed_column",
                f"{column_key} is a fixed column and cannot be deleted",
            )
        payload = {
            "view_key": str(view_key or "").strip(),
            "column_key": str(column_key or "").strip(),
            "label": str(existing["label"] or column_key),
            "value_type": str(existing["value_type"] or "text"),
            "order_index": int(existing["order_index"] or 1000),
            "created_by": str(existing["created_by"] or ""),
            "is_deleted": 1,
        }
        self.db.execute(
            """
            UPDATE cloud_custom_columns SET
                updated_at=?,
                revision=revision + 1,
                is_deleted=1,
                deleted_at=?,
                raw_json=?
            WHERE org_id=? AND view_key=? AND column_key=?
            """,
            (
                now,
                now,
                _json(payload),
                self.org_id,
                str(view_key or "").strip(),
                str(column_key or "").strip(),
            ),
        )

    def _create_vendor_row(
        self, *, vendor_uid: str = "", vendor_number: str, vendor_name: str
    ) -> None:
        now = _sqlite_now()
        vendor_uid = str(vendor_uid or "").strip() or f"vendor-{uuid.uuid4().hex}"
        payload = {
            "vendor_id": vendor_uid,
            "vendor_number": str(vendor_number or "").strip(),
            "vendor_name": str(vendor_name or "").strip(),
            "normalized_vendor_name": _normalize_name(vendor_name),
        }
        self.db.execute(
            """
            INSERT INTO cloud_vendor_master(
                org_id,
                vendor_id,
                vendor_number,
                vendor_name,
                normalized_vendor_name,
                raw_json,
                source,
                created_at,
                updated_at,
                revision,
                is_deleted,
                deleted_at
            ) VALUES(?,?,?,?,?,?,?,?,?,1,0,NULL)
            """,
            (
                self.org_id,
                vendor_uid,
                str(vendor_number or "").strip(),
                str(vendor_name or "").strip(),
                _normalize_name(vendor_name),
                _json(payload),
                "manual",
                now,
                now,
            ),
        )

    def _soft_delete_vendor_row(self, *, vendor_uid: str) -> None:
        now = _sqlite_now()
        self.db.execute(
            """
            UPDATE cloud_vendor_master
            SET is_deleted=1, deleted_at=?, updated_at=?, revision=revision+1
            WHERE org_id=? AND vendor_id=? AND COALESCE(is_deleted,0)=0
            """,
            (now, now, self.org_id, vendor_uid),
        )

    def _rename_vendor_row(self, *, vendor_uid: str, vendor_name: str) -> None:
        now = _sqlite_now()
        row = self.db.fetchone(
            """
            SELECT vendor_number, raw_json
            FROM cloud_vendor_master
            WHERE org_id=? AND vendor_id=?
            """,
            (self.org_id, vendor_uid),
        )
        if row is None:
            raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")
        payload = _json_dict(row["raw_json"])
        payload["vendor_id"] = str(vendor_uid or "").strip()
        payload["vendor_number"] = str(row["vendor_number"] or vendor_uid).strip()
        payload["vendor_name"] = str(vendor_name or "").strip()
        payload["normalized_vendor_name"] = _normalize_name(vendor_name)
        self.db.execute(
            """
            UPDATE cloud_vendor_master
            SET vendor_name=?, normalized_vendor_name=?, raw_json=?, updated_at=?, revision=revision+1,
                is_deleted=0, deleted_at=NULL
            WHERE org_id=? AND vendor_id=?
            """,
            (
                str(vendor_name or "").strip(),
                _normalize_name(vendor_name),
                _json(payload),
                now,
                self.org_id,
                vendor_uid,
            ),
        )

    def _set_vendor_number_row(self, *, vendor_uid: str, vendor_number: str) -> None:
        now = _sqlite_now()
        row = self.db.fetchone(
            """
            SELECT vendor_name, normalized_vendor_name, raw_json
            FROM cloud_vendor_master
            WHERE org_id=? AND vendor_id=?
            """,
            (self.org_id, vendor_uid),
        )
        if row is None:
            raise MutationRejected(404, "entity_not_found", "vendor master row no longer exists")
        payload = _json_dict(row["raw_json"])
        payload["vendor_id"] = str(vendor_uid or "").strip()
        payload["vendor_number"] = str(vendor_number or "").strip()
        payload["vendor_name"] = str(row["vendor_name"] or "")
        payload["normalized_vendor_name"] = str(row["normalized_vendor_name"] or "")
        self.db.execute(
            """
            UPDATE cloud_vendor_master
            SET vendor_number=?, raw_json=?, updated_at=?, revision=revision+1,
                is_deleted=0, deleted_at=NULL
            WHERE org_id=? AND vendor_id=?
            """,
            (
                str(vendor_number or "").strip(),
                _json(payload),
                now,
                self.org_id,
                vendor_uid,
            ),
        )

    def _set_vendor_scope_row(self, *, vendor_uid: str, scope_of_work: str) -> None:
        now = _sqlite_now()
        self.db.execute(
            """
            UPDATE cloud_vendor_master
            SET scope_of_work=?, updated_at=?, revision=revision+1
            WHERE org_id=? AND vendor_id=?
            """,
            (str(scope_of_work or "").strip(), now, self.org_id, vendor_uid),
        )

    def _ensure_tables(self) -> None:
        statements = (
            """
            CREATE TABLE IF NOT EXISTS business_revisions(
                entity_key TEXT PRIMARY KEY,
                revision INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS business_mutations(
                audit_id TEXT PRIMARY KEY,
                operation_id TEXT NOT NULL,
                diagnostics_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                client_mutation_id TEXT NOT NULL DEFAULT '',
                actor_session_id TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
                operation TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL DEFAULT '',
                base_revision INTEGER NOT NULL,
                revision INTEGER NOT NULL,
                guard_revisions_json TEXT NOT NULL DEFAULT '{}',
                payload_json TEXT NOT NULL,
                impact_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS business_compute_jobs(
                job_id TEXT PRIMARY KEY,
                audit_id TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                diagnostics_id TEXT NOT NULL,
                job_type TEXT NOT NULL,
                cache_scopes_json TEXT NOT NULL,
                project_ids_json TEXT NOT NULL DEFAULT '[]',
                source_key TEXT NOT NULL DEFAULT '',
                source_batch_id TEXT NOT NULL DEFAULT '',
                source_detail TEXT NOT NULL DEFAULT '',
                rows_imported INTEGER NOT NULL DEFAULT 0,
                rows_skipped INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'queued',
                progress_stage TEXT NOT NULL DEFAULT 'queued',
                progress_current INTEGER NOT NULL DEFAULT 0,
                progress_total INTEGER NOT NULL DEFAULT 1,
                progress_updated_at TEXT NOT NULL DEFAULT '',
                cancel_requested_at TEXT,
                cancel_requested_by TEXT NOT NULL DEFAULT '',
                cancelled_at TEXT,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS business_diagnostics(
                diagnostics_id TEXT PRIMARY KEY,
                operation_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                severity TEXT NOT NULL,
                component TEXT NOT NULL,
                message TEXT NOT NULL,
                context_json TEXT NOT NULL,
                redacted INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS business_report_snapshots(
                report_id TEXT PRIMARY KEY,
                client_snapshot_id TEXT NOT NULL DEFAULT '',
                actor_session_id TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
                report_type TEXT NOT NULL,
                title TEXT NOT NULL,
                snapshot_version TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                generated_by TEXT NOT NULL,
                scope_type TEXT NOT NULL DEFAULT 'project',
                scope_key TEXT NOT NULL DEFAULT '',
                project_ids_json TEXT NOT NULL,
                source_snapshot_versions_json TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
        )
        for statement in statements:
            self.db.execute(statement)
        columns = {
            str(row["name"] or "").strip()
            for row in self.db.fetchall("PRAGMA table_info(business_compute_jobs)")
        }
        mutation_columns = {
            str(row["name"] or "").strip()
            for row in self.db.fetchall("PRAGMA table_info(business_mutations)")
        }
        report_columns = {
            str(row["name"] or "").strip()
            for row in self.db.fetchall("PRAGMA table_info(business_report_snapshots)")
        }
        if "guard_revisions_json" not in mutation_columns:
            self.db.execute(
                """
                ALTER TABLE business_mutations
                ADD COLUMN guard_revisions_json TEXT NOT NULL DEFAULT '{}'
                """
            )
        if "client_mutation_id" not in mutation_columns:
            self.db.execute(
                """
                ALTER TABLE business_mutations
                ADD COLUMN client_mutation_id TEXT NOT NULL DEFAULT ''
                """
            )
        if "actor_session_id" not in mutation_columns:
            self.db.execute(
                """
                ALTER TABLE business_mutations
                ADD COLUMN actor_session_id TEXT NOT NULL DEFAULT ''
                """
            )
        if "idempotency_key" not in mutation_columns:
            self.db.execute(
                """
                ALTER TABLE business_mutations
                ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''
                """
            )
        if "client_snapshot_id" not in report_columns:
            self.db.execute(
                """
                ALTER TABLE business_report_snapshots
                ADD COLUMN client_snapshot_id TEXT NOT NULL DEFAULT ''
                """
            )
        if "actor_session_id" not in report_columns:
            self.db.execute(
                """
                ALTER TABLE business_report_snapshots
                ADD COLUMN actor_session_id TEXT NOT NULL DEFAULT ''
                """
            )
        if "idempotency_key" not in report_columns:
            self.db.execute(
                """
                ALTER TABLE business_report_snapshots
                ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''
                """
            )
        self.db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_business_report_snapshots_idempotency_key
            ON business_report_snapshots(idempotency_key)
            WHERE idempotency_key <> ''
            """
        )
        if "project_ids_json" not in columns:
            self.db.execute(
                """
                ALTER TABLE business_compute_jobs
                ADD COLUMN project_ids_json TEXT NOT NULL DEFAULT '[]'
                """
            )
        if "source_key" not in columns:
            self.db.execute(
                """
                ALTER TABLE business_compute_jobs
                ADD COLUMN source_key TEXT NOT NULL DEFAULT ''
                """
            )
        if "source_batch_id" not in columns:
            self.db.execute(
                """
                ALTER TABLE business_compute_jobs
                ADD COLUMN source_batch_id TEXT NOT NULL DEFAULT ''
                """
            )
        if "source_detail" not in columns:
            self.db.execute(
                """
                ALTER TABLE business_compute_jobs
                ADD COLUMN source_detail TEXT NOT NULL DEFAULT ''
                """
            )
        if "rows_imported" not in columns:
            self.db.execute(
                """
                ALTER TABLE business_compute_jobs
                ADD COLUMN rows_imported INTEGER NOT NULL DEFAULT 0
                """
            )
        if "rows_skipped" not in columns:
            self.db.execute(
                """
                ALTER TABLE business_compute_jobs
                ADD COLUMN rows_skipped INTEGER NOT NULL DEFAULT 0
                """
            )
        for name, declaration in (
            ("progress_stage", "TEXT NOT NULL DEFAULT 'queued'"),
            ("progress_current", "INTEGER NOT NULL DEFAULT 0"),
            ("progress_total", "INTEGER NOT NULL DEFAULT 1"),
            ("progress_updated_at", "TEXT NOT NULL DEFAULT ''"),
            ("cancel_requested_at", "TEXT"),
            ("cancel_requested_by", "TEXT NOT NULL DEFAULT ''"),
            ("cancelled_at", "TEXT"),
        ):
            if name not in columns:
                self.db.execute(
                    f"ALTER TABLE business_compute_jobs ADD COLUMN {name} {declaration}"
                )


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical_entity_parts(
    body: MutationDryRunRequest,
    *payload_keys: str,
    require_payload_keys: bool = False,
) -> tuple[str, ...]:
    entity_id = str(body.entity_id or "").strip()
    parts = tuple(part.strip() for part in entity_id.split(":"))
    if len(parts) != len(payload_keys) or any(not part for part in parts):
        raise MutationRejected(400, "invalid_entity_id", "entity_id is not canonical")
    for payload_key, canonical_value in zip(payload_keys, parts, strict=True):
        if payload_key not in body.payload:
            if require_payload_keys:
                raise MutationRejected(
                    400,
                    "missing_identity",
                    f"payload {payload_key} is required",
                )
            continue
        payload_value = str(body.payload.get(payload_key) or "").strip()
        if payload_value != canonical_value:
            raise MutationRejected(
                400,
                "entity_id_mismatch",
                f"payload {payload_key} does not match canonical entity_id",
            )
    return parts


def _flow_text(value: object) -> str:
    return "" if value is None else str(value)


def _flow_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _flow_float(value: object, default: float) -> float:
    if value in (None, ""):
        return float(default)
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(default)


def _flow_raw_json_text(raw_json: object, fallback_row: Mapping[str, object]) -> str:
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            json.loads(raw_json)
            return raw_json
        except json.JSONDecodeError:
            return json.dumps({"raw_json": raw_json}, ensure_ascii=False, sort_keys=True)
    if isinstance(raw_json, Mapping):
        return json.dumps(dict(raw_json), ensure_ascii=False, sort_keys=True)
    return json.dumps(dict(fallback_row), ensure_ascii=False, sort_keys=True)


def _flow_value(name: str, value: object) -> object:
    if name == "source_row":
        return _flow_int(value)
    if name in {"imported_at", "updated_at"}:
        return _flow_float(value, time.time())
    if name == "raw_json":
        return "{}" if value in (None, "") else str(value)
    return _flow_text(value)


def _compute_job_summary(row) -> ComputeJobSummary:
    return ComputeJobSummary(
        job_id=str(row["job_id"] or ""),
        audit_id=str(row["audit_id"] or ""),
        operation_id=str(row["operation_id"] or ""),
        diagnostics_id=str(row["diagnostics_id"] or ""),
        job_type=str(row["job_type"] or ""),
        status=str(row["status"] or "queued"),  # type: ignore[arg-type]
        cache_scopes=[
            str(item)
            for item in _json_loads(row["cache_scopes_json"], default=[])
            if str(item or "").strip()
        ],
        project_ids=[
            str(item)
            for item in _json_loads(row["project_ids_json"], default=[])
            if str(item or "").strip()
        ],
        source_key=str(row["source_key"] or ""),
        source_batch_id=str(row["source_batch_id"] or ""),
        source_detail=str(row["source_detail"] or ""),
        rows_imported=int(row["rows_imported"] or 0),
        rows_skipped=int(row["rows_skipped"] or 0),
        progress_stage=str(row["progress_stage"] or "queued"),
        progress_current=max(0, int(row["progress_current"] or 0)),
        progress_total=max(1, int(row["progress_total"] or 1)),
        progress_updated_at=str(row["progress_updated_at"] or ""),
        cancel_requested_at=str(row["cancel_requested_at"] or ""),
        cancelled_at=str(row["cancelled_at"] or ""),
        created_at=str(row["created_at"] or ""),
    )


def _compute_job_response(row) -> ComputeJobResponse:
    return ComputeJobResponse(**_compute_job_summary(row).model_dump())


def _json_dict(raw: Any) -> dict[str, Any]:
    value = _json_loads(raw, default={})
    return value if isinstance(value, dict) else {}


def _normalize_name(value: str) -> str:
    return " ".join(str(value or "").casefold().split())


def _sqlite_now() -> str:
    return str(time.time())


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _is_sub_row(value: str) -> bool:
    text = str(value or "").strip()
    return text in {"1", "true", "True", "yes", "on", _SUB_ROW_LABEL}


def _user_can_edit_project(user: UserContext, project_uid: str) -> bool:
    role = str(user.role or "").strip()
    if role in {"super_admin", "admin"}:
        return True
    allowed = {str(pid).strip() for pid in user.project_ids if str(pid).strip()}
    return str(project_uid or "").strip() in allowed


def _user_can_edit_global_master(user: UserContext) -> bool:
    return str(user.role or "").strip() in {"super_admin", "admin", "editor"}


def _stored_report(row) -> Any:
    from .repository import StoredReportSnapshot

    return StoredReportSnapshot(
        report_id=str(row["report_id"] or ""),
        report_type=str(row["report_type"] or ""),
        title=str(row["title"] or ""),
        snapshot_version=str(row["snapshot_version"] or ""),
        generated_at=str(row["generated_at"] or ""),
        generated_by=str(row["generated_by"] or ""),
        scope_type=str(row["scope_type"] or "project"),
        scope_key=str(row["scope_key"] or ""),
        project_ids=tuple(_json_loads(row["project_ids_json"], default=[])),
        source_snapshot_versions=dict(
            _json_loads(row["source_snapshot_versions_json"], default={})
        ),
        payload=dict(_json_loads(row["payload_json"], default={})),
    )


def _json_loads(raw: Any, *, default: Any) -> Any:
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        value = json.loads(text)
    except Exception:
        return default
    return value if isinstance(value, type(default)) else default

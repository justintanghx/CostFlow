"""Postgres-backed business repository.

This implementation is intentionally small and transaction-first. It keeps one
revision row per business entity key, writes an audit row, then enqueues the
compute jobs derived from the impact graph in the same transaction.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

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
    ReportSnapshotCreateRequest,
    ReportSnapshotListResponse,
    ReportSnapshotResponse,
    ReportSnapshotSummary,
    SourceImportRequest,
    SourceImportResponse,
    SourceMetaRecord,
    UserContext,
)
from .permissions import PermissionRule
from .repository import (
    ComputeJobNotFound,
    ReportSnapshotNotFound,
    RevisionConflict,
    StoredReportSnapshot,
    UnknownImpact,
    _entity_key,
    _guard_revisions,
    _job_project_ids,
    _job_source_scope,
    _report_generated_at,
    _report_snapshot_version,
    _report_summary,
    _source_meta_record,
    _user_can_access_compute_job,
    _user_can_access_report,
)

FLOW_TRANSACTION_COLUMNS = (
    "record_key",
    "source_key",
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
)


class PostgresBusinessRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb

        entity_key = _entity_key(body)
        guard_revisions = dict(_guard_revisions(body, primary_entity_key=entity_key))
        expected_revisions = {entity_key: int(body.base_revision), **guard_revisions}
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                existing = await self._mutation_by_idempotency_key(
                    cur,
                    str(body.idempotency_key or body.client_mutation_id or "").strip(),
                )
                if existing is not None:
                    return await self._mutation_response_from_row(cur, existing)
                for revision_key in sorted(expected_revisions):
                    await cur.execute(
                        """
                        insert into business_revisions(entity_key, revision)
                        values (%s, 0)
                        on conflict(entity_key) do nothing
                        """,
                        (revision_key,),
                    )
                current_revisions: dict[str, int] = {}
                for revision_key in sorted(expected_revisions):
                    await cur.execute(
                        """
                        select revision
                        from business_revisions
                        where entity_key = %s
                        for update
                        """,
                        (revision_key,),
                    )
                    row = await cur.fetchone()
                    current_revision = int(row["revision"]) if row else 0
                    expected_revision = expected_revisions[revision_key]
                    if expected_revision != current_revision:
                        raise RevisionConflict(
                            current_revision,
                            entity_key=revision_key,
                            expected_revision=expected_revision,
                        )
                    current_revisions[revision_key] = current_revision
                next_revision = current_revisions.get(entity_key, 0) + 1
                audit_id = uuid.uuid4().hex
                for revision_key in sorted(current_revisions):
                    await cur.execute(
                        """
                        update business_revisions
                        set revision = %s, updated_at = now()
                        where entity_key = %s
                        """,
                        (current_revisions[revision_key] + 1, revision_key),
                    )
                await cur.execute(
                    """
                    insert into business_mutations(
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
                        guard_revisions,
                        payload,
                        impact
                    )
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                        body.entity_id,
                        body.base_revision,
                        next_revision,
                        Jsonb(guard_revisions),
                        Jsonb(body.payload),
                        Jsonb(impact.model_dump()),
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
                    await cur.execute(
                        """
                        insert into business_compute_jobs(
                            job_id,
                            audit_id,
                            operation_id,
                            diagnostics_id,
                            job_type,
                            cache_scopes,
                            project_ids,
                            source_key,
                            source_batch_id,
                            source_detail,
                            rows_imported,
                            rows_skipped,
                            status
                        )
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            job.job_id,
                            audit_id,
                            operation_id,
                            diagnostics_id,
                            job.job_type,
                            Jsonb(job.cache_scopes),
                            Jsonb(job.project_ids),
                            job.source_key,
                            job.source_batch_id,
                            "",
                            0,
                            0,
                            job.status,
                        ),
                    )
        return MutationCommitResponse(
            revision=next_revision,
            audit_id=audit_id,
            operation_id=operation_id,
            diagnostics_id=diagnostics_id,
            impacted=impact,
            queued_jobs=queued_jobs,
        )

    async def _mutation_by_idempotency_key(self, cur, idempotency_key: str):
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            return None
        await cur.execute(
            """
            select *
            from business_mutations
            where idempotency_key = %s
            """,
            (clean_key,),
        )
        return await cur.fetchone()

    async def _mutation_response_from_row(self, cur, row) -> MutationCommitResponse:
        audit_id = str(row["audit_id"] or "")
        await cur.execute(
            """
            select
                job_id,
                audit_id,
                operation_id,
                diagnostics_id,
                job_type,
                cache_scopes,
                project_ids,
                source_key,
                source_batch_id,
                source_detail,
                rows_imported,
                rows_skipped,
                status,
                created_at
            from business_compute_jobs
            where audit_id = %s
            order by created_at, job_id
            """,
            (audit_id,),
        )
        job_rows = await cur.fetchall()
        return MutationCommitResponse(
            revision=int(row["revision"] or 0),
            audit_id=audit_id,
            operation_id=str(row["operation_id"] or ""),
            diagnostics_id=str(row["diagnostics_id"] or ""),
            impacted=ImpactRule(**dict(row["impact"] or {})),
            queued_jobs=[
                QueuedJob(
                    job_id=str(job["job_id"] or ""),
                    job_type=str(job["job_type"] or ""),
                    status=str(job["status"] or "queued"),  # type: ignore[arg-type]
                    cache_scopes=[
                        str(item) for item in (job["cache_scopes"] or []) if str(item).strip()
                    ],
                    project_ids=[
                        str(item) for item in (job["project_ids"] or []) if str(item).strip()
                    ],
                    source_key=str(job["source_key"] or ""),
                    source_batch_id=str(job["source_batch_id"] or ""),
                )
                for job in job_rows
            ],
        )

    async def _source_import_response_from_row(self, cur, row) -> SourceImportResponse:
        audit_id = str(row["audit_id"] or "")
        payload_raw = row["payload"] or {}
        payload = (
            dict(payload_raw)
            if isinstance(payload_raw, dict)
            else json.loads(str(payload_raw or "{}"))
        )
        impact_raw = row["impact"] or {}
        impact = ImpactRule(
            **(
                dict(impact_raw)
                if isinstance(impact_raw, dict)
                else json.loads(str(impact_raw or "{}"))
            )
        )
        source_kind = str(row["entity_type"] or "")
        source_key = str(row["entity_id"] or "")
        source_batch_id = str(payload.get("source_batch_id") or "")
        await cur.execute(
            """
            select
                job_id,
                audit_id,
                operation_id,
                diagnostics_id,
                job_type,
                cache_scopes,
                project_ids,
                source_key,
                source_batch_id,
                source_detail,
                rows_imported,
                rows_skipped,
                status,
                created_at
            from business_compute_jobs
            where audit_id = %s
            order by created_at, job_id
            """,
            (audit_id,),
        )
        job_rows = await cur.fetchall()
        rows_imported = 0
        rows_skipped = max(0, int(payload.get("rows_skipped") or 0))
        if job_rows:
            rows_imported = max(int(job["rows_imported"] or 0) for job in job_rows)
            rows_skipped = max(int(job["rows_skipped"] or 0) for job in job_rows)
        await cur.execute(
            """
            select source_key, updated_at, status, detail, excel_path
            from data_source_meta
            where source_key = %s
            """,
            (source_key,),
        )
        source_meta_row = await cur.fetchone()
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
                    cache_scopes=[
                        str(item) for item in (job["cache_scopes"] or []) if str(item).strip()
                    ],
                    project_ids=[
                        str(item) for item in (job["project_ids"] or []) if str(item).strip()
                    ],
                    source_key=str(job["source_key"] or ""),
                    source_batch_id=str(job["source_batch_id"] or ""),
                )
                for job in job_rows
            ],
        )

    async def record_client_diagnostic(
        self,
        body: ClientDiagnosticRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ClientDiagnosticResponse:
        from psycopg import AsyncConnection
        from psycopg.types.json import Jsonb

        conn = await AsyncConnection.connect(self._dsn)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    insert into business_diagnostics(
                        diagnostics_id,
                        operation_id,
                        user_id,
                        severity,
                        component,
                        message,
                        context,
                        redacted
                    )
                    values (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        diagnostics_id,
                        operation_id,
                        user.user_id,
                        body.severity,
                        body.component,
                        body.message,
                        Jsonb(body.context),
                        body.redacted,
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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        where = ["true"]
        params: list[object] = []
        if user_id:
            where.append("user_id = %s")
            params.append(user_id)
        if component:
            where.append("component = %s")
            params.append(component)
        if severity:
            where.append("severity = %s")
            params.append(severity)
        if machine_id:
            where.append("context ->> 'machine_id' = %s")
            params.append(machine_id)
        params.extend([limit + 1, offset])
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    select diagnostics_id,
                           operation_id,
                           user_id,
                           severity,
                           component,
                           message,
                           context,
                           redacted,
                           created_at
                    from business_diagnostics
                    where {" and ".join(where)}
                    order by created_at desc
                    limit %s offset %s
                    """,
                    params,
                )
                rows = await cur.fetchall()
        return ClientDiagnosticListResponse(
            items=[
                ClientDiagnosticItem(
                    diagnostics_id=str(row["diagnostics_id"] or ""),
                    operation_id=str(row["operation_id"] or ""),
                    user_id=str(row["user_id"] or ""),
                    severity=str(row["severity"] or ""),
                    component=str(row["component"] or ""),
                    message=str(row["message"] or ""),
                    context=dict(row["context"] or {}),
                    redacted=bool(row["redacted"]),
                    created_at=str(row["created_at"] or ""),
                )
                for row in rows[:limit]
            ],
            limit=limit,
            offset=offset,
            has_more=len(rows) > limit,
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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb

        source_kind = str(body.source_kind or "").strip()
        if source_kind not in {"external_costs", "source_rows"}:
            raise UnknownImpact
        entity_key = f"{source_kind}:{source_key}"
        idempotency_key = str(body.idempotency_key or body.client_import_id or "").strip()
        source_batch_id = uuid.uuid4().hex
        payload = body.model_dump(mode="python")
        payload["source_batch_id"] = source_batch_id
        current_ts = datetime.now(UTC).timestamp()
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                existing = await self._mutation_by_idempotency_key(cur, idempotency_key)
                if existing is not None:
                    return await self._source_import_response_from_row(cur, existing)
                await cur.execute(
                    """
                    insert into business_revisions(entity_key, revision)
                    values (%s, 0)
                    on conflict(entity_key) do nothing
                    """,
                    (entity_key,),
                )
                await cur.execute(
                    """
                    select revision
                    from business_revisions
                    where entity_key = %s
                    for update
                    """,
                    (entity_key,),
                )
                row = await cur.fetchone()
                current_revision = int(row["revision"]) if row else 0
                if int(body.base_revision) != current_revision:
                    raise RevisionConflict(
                        current_revision,
                        entity_key=entity_key,
                        expected_revision=int(body.base_revision),
                    )
                next_revision = current_revision + 1
                audit_id = uuid.uuid4().hex
                await cur.execute(
                    """
                    update business_revisions
                    set revision = %s, updated_at = now()
                    where entity_key = %s
                    """,
                    (next_revision, entity_key),
                )
                await cur.execute(
                    """
                    insert into business_mutations(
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
                        payload,
                        impact
                    )
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        audit_id,
                        operation_id,
                        diagnostics_id,
                        user.user_id,
                        entity_key,
                        str(body.client_import_id or idempotency_key).strip(),
                        str(body.actor_session_id or "").strip(),
                        idempotency_key,
                        "import",
                        source_kind,
                        source_key,
                        body.base_revision,
                        next_revision,
                        Jsonb(payload),
                        Jsonb(impact.model_dump()),
                    ),
                )
                if source_kind == "external_costs":
                    await cur.execute(
                        "delete from external_cost_snapshots where source_key = %s",
                        (source_key,),
                    )
                    rows_imported = 0
                    for import_row in body.rows:
                        cost_code = str(import_row.get("cost_code") or "").strip()
                        if not cost_code:
                            continue
                        await cur.execute(
                            """
                            insert into external_cost_snapshots(
                                source_key,
                                cost_code,
                                incurred_cost,
                                pending_cost,
                                dynamic_cost,
                                source_record_id,
                                request_no,
                                updated_at,
                                imported_at,
                                raw_json
                            )
                            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                source_key,
                                cost_code,
                                float(import_row.get("incurred_cost") or 0.0),
                                import_row.get("pending_cost"),
                                import_row.get("dynamic_cost"),
                                str(import_row.get("source_record_id") or ""),
                                str(import_row.get("request_no") or ""),
                                float(import_row.get("updated_at") or current_ts),
                                current_ts,
                                Jsonb(dict(import_row.get("raw") or {})),
                            ),
                        )
                        rows_imported += 1
                else:
                    await cur.execute(
                        "delete from source_transactions where source_key = %s",
                        (source_key,),
                    )
                    rows_imported = 0
                    for import_row in body.rows:
                        record_key = str(import_row.get("record_key") or "").strip()
                        if not record_key:
                            continue
                        normalized = {
                            name: import_row.get(name) for name in FLOW_TRANSACTION_COLUMNS
                        }
                        normalized["record_key"] = record_key
                        normalized["source_key"] = source_key
                        normalized["updated_at"] = normalized.get("updated_at") or current_ts
                        normalized["imported_at"] = normalized.get("imported_at") or current_ts
                        raw_json = _flow_raw_json_payload(normalized.get("raw_json"), import_row)
                        await cur.execute(
                            """
                            insert into source_transactions(
                                source_key,
                                record_key,
                                flow_type,
                                request_no,
                                status,
                                desc_project,
                                has_attachment,
                                url,
                                attachment_count,
                                desc_reason,
                                desc_details,
                                desc_cost_code,
                                sw_cost_code,
                                payer,
                                payee,
                                amount,
                                flow_split_amount,
                                sw_split_amount,
                                d_door_numbers,
                                fg_door_numbers,
                                desc_project_addr,
                                sw_project_addr,
                                split_row_type,
                                split_basis,
                                remark,
                                source_artifact_path,
                                source_sheet,
                                source_row,
                                source_record_id,
                                imported_at,
                                updated_at,
                                raw_json,
                                source_batch_id
                            )
                            values (
                                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s
                            )
                            """,
                            (
                                source_key,
                                record_key,
                                _flow_text(normalized.get("flow_type")),
                                _flow_text(normalized.get("request_no")),
                                _flow_text(normalized.get("status")),
                                _flow_text(normalized.get("desc_project")),
                                _flow_text(normalized.get("has_attachment")),
                                _flow_text(normalized.get("url")),
                                _flow_text(normalized.get("attachment_count")),
                                _flow_text(normalized.get("desc_reason")),
                                _flow_text(normalized.get("desc_details")),
                                _flow_text(normalized.get("desc_cost_code")),
                                _flow_text(normalized.get("sw_cost_code")),
                                _flow_text(normalized.get("payer")),
                                _flow_text(normalized.get("payee")),
                                _flow_text(normalized.get("amount")),
                                _flow_text(normalized.get("flow_split_amount")),
                                _flow_text(normalized.get("sw_split_amount")),
                                _flow_text(normalized.get("d_door_numbers")),
                                _flow_text(normalized.get("fg_door_numbers")),
                                _flow_text(normalized.get("desc_project_addr")),
                                _flow_text(normalized.get("sw_project_addr")),
                                _flow_text(normalized.get("split_row_type")),
                                _flow_text(normalized.get("split_basis")),
                                _flow_text(normalized.get("remark")),
                                _flow_text(normalized.get("source_artifact_path")),
                                _flow_text(normalized.get("source_sheet")),
                                _flow_int(normalized.get("source_row")),
                                _flow_text(normalized.get("source_record_id")),
                                _flow_float(normalized.get("imported_at"), current_ts),
                                _flow_float(normalized.get("updated_at"), current_ts),
                                Jsonb(raw_json),
                                source_batch_id,
                            ),
                        )
                        rows_imported += 1
                    await cur.execute(
                        """
                        insert into source_import_batches(
                            source_batch_id,
                            source_key,
                            source_kind,
                            source_detail,
                            rows_imported,
                            rows_skipped,
                            imported_at,
                            raw_json
                        )
                        values (%s, %s, %s, %s, %s, %s, %s, %s)
                        on conflict(source_batch_id) do update set
                            source_key = excluded.source_key,
                            source_kind = excluded.source_kind,
                            source_detail = excluded.source_detail,
                            rows_imported = excluded.rows_imported,
                            rows_skipped = excluded.rows_skipped,
                            imported_at = excluded.imported_at,
                            raw_json = excluded.raw_json
                        """,
                        (
                            source_batch_id,
                            source_key,
                            source_kind,
                            str(body.source_detail or "").strip(),
                            rows_imported,
                            max(0, int(body.rows_skipped or 0)),
                            current_ts,
                            Jsonb(
                                {
                                    "operation_id": operation_id,
                                    "diagnostics_id": diagnostics_id,
                                }
                            ),
                        ),
                    )
                source_meta = SourceMetaRecord(
                    source_key=source_key,
                    updated_at=current_ts,
                    status="success",
                    detail=(
                        f"imported {rows_imported} external cost rows"
                        if source_kind == "external_costs"
                        else f"imported {rows_imported} source rows"
                    ),
                    excel_path=str(body.source_detail or "").strip(),
                )
                await cur.execute(
                    """
                    insert into data_source_meta(
                        source_key,
                        updated_at,
                        status,
                        detail,
                        excel_path
                    )
                    values (%s, %s, %s, %s, %s)
                    on conflict(source_key) do update set
                        updated_at = excluded.updated_at,
                        status = excluded.status,
                        detail = excluded.detail,
                        excel_path = excluded.excel_path
                    """,
                    (
                        source_meta.source_key,
                        float(source_meta.updated_at),
                        source_meta.status,
                        source_meta.detail,
                        source_meta.excel_path,
                    ),
                )
                queued_jobs: list[QueuedJob] = []
                for job_type in impact.compute_jobs:
                    job = QueuedJob(
                        job_id=uuid.uuid4().hex,
                        job_type=job_type,
                        cache_scopes=list(impact.cache_scopes),
                        project_ids=[],
                        source_key=source_key,
                        source_batch_id=source_batch_id,
                    )
                    queued_jobs.append(job)
                    await cur.execute(
                        """
                        insert into business_compute_jobs(
                            job_id,
                            audit_id,
                            operation_id,
                            diagnostics_id,
                            job_type,
                            cache_scopes,
                            project_ids,
                            source_key,
                            source_batch_id,
                            source_detail,
                            rows_imported,
                            rows_skipped,
                            status
                        )
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            job.job_id,
                            audit_id,
                            operation_id,
                            diagnostics_id,
                            job.job_type,
                            Jsonb(job.cache_scopes),
                            Jsonb(job.project_ids),
                            job.source_key,
                            job.source_batch_id,
                            str(body.source_detail or "").strip(),
                            rows_imported,
                            max(0, int(body.rows_skipped or 0)),
                            job.status,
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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        entity_key = f"{str(source_kind or '').strip()}:{str(source_key or '').strip()}"
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select revision
                    from business_revisions
                    where entity_key = %s
                    """,
                    (entity_key,),
                )
                row = await cur.fetchone()
        return int(row["revision"]) if row else 0

    async def permission_rules(self, *, user_id: str, action: str) -> list[PermissionRule]:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select action, effect, coalesce(scope_type, 'global') as scope_type,
                           coalesce(scope_value, '') as scope_value
                    from cloud_permission_rules
                    where org_id = 'local'
                      and subject_type = 'user'
                      and subject_id = %s
                      and action = %s
                      and coalesce(is_deleted, 0) = 0
                    """,
                    (str(user_id or "").strip(), str(action or "").strip()),
                )
                rows = await cur.fetchall()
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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select project_type
                    from cloud_project_profile
                    where org_id = 'local'
                      and project_id = %s
                      and coalesce(is_deleted, 0) = 0
                    """,
                    (str(project_id or "").strip(),),
                )
                row = await cur.fetchone()
        return str(row["project_type"] or "") if row else ""

    async def project_cost_owner(self, *, project_id: str) -> str:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select cost_owner
                    from cloud_project_profile
                    where org_id = 'local'
                      and project_id = %s
                      and coalesce(is_deleted, 0) = 0
                    """,
                    (str(project_id or "").strip(),),
                )
                row = await cur.fetchone()
        return str(row["cost_owner"] or "") if row else ""

    async def queue_counts(self) -> QueueCounts:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        counts = QueueCounts()
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select status, count(*) as count
                    from business_compute_jobs
                    group by status
                    """
                )
                rows = await cur.fetchall()
        for row in rows:
            status = str(row["status"])
            count = int(row["count"])
            if status == "queued":
                counts.queued = count
            elif status == "running":
                counts.running = count
            elif status == "failed":
                counts.failed = count
            elif status == "done":
                counts.done = count
        return counts

    async def get_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select
                        job_id,
                        audit_id,
                        operation_id,
                        diagnostics_id,
                        job_type,
                        cache_scopes,
                        project_ids,
                        source_key,
                        source_batch_id,
                        source_detail,
                        rows_imported,
                        rows_skipped,
                        status,
                        created_at
                    from business_compute_jobs
                    where job_id = %s
                    """,
                    (str(job_id or "").strip(),),
                )
                row = await cur.fetchone()
        if row is None:
            raise ComputeJobNotFound(str(job_id))
        summary = _compute_job_summary(row)
        if not _user_can_access_compute_job(tuple(summary.project_ids), user):
            raise ComputeJobNotFound(str(job_id))
        return ComputeJobResponse(**summary.model_dump())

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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select
                        job_id,
                        audit_id,
                        operation_id,
                        diagnostics_id,
                        job_type,
                        cache_scopes,
                        project_ids,
                        source_key,
                        source_batch_id,
                        source_detail,
                        rows_imported,
                        rows_skipped,
                        status,
                        created_at
                    from business_compute_jobs
                    order by created_at desc, job_id desc
                    """
                )
                rows = await cur.fetchall()
        items = [_compute_job_summary(row) for row in rows]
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
        items = [
            item for item in items if _user_can_access_compute_job(tuple(item.project_ids), user)
        ]
        bounded_offset = max(0, int(offset or 0))
        bounded_limit = max(1, min(int(limit or 50), 200))
        window = items[bounded_offset : bounded_offset + bounded_limit + 1]
        return ComputeJobListResponse(
            items=window[:bounded_limit],
            limit=bounded_limit,
            offset=bounded_offset,
            has_more=len(window) > bounded_limit,
        )

    async def run_queued_compute_jobs(self, *, max_jobs: int = 50) -> ComputeJobRunResponse:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        bounded_limit = max(1, min(int(max_jobs or 50), 200))
        items: list[ComputeJobRunItem] = []
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select job_id, job_type
                    from business_compute_jobs
                    where status = 'queued'
                    order by created_at, job_id
                    limit %s
                    for update skip locked
                    """,
                    (bounded_limit,),
                )
                rows = await cur.fetchall()
                for row in rows:
                    result = execute_compute_job(str(row["job_type"] or ""))
                    job_id = str(row["job_id"] or "")
                    await cur.execute(
                        """
                        update business_compute_jobs
                        set status = %s,
                            attempts = attempts + 1,
                            locked_at = now(),
                            finished_at = now(),
                            last_error = %s
                        where job_id = %s and status = 'queued'
                        """,
                        (
                            result.status,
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

    async def _report_by_idempotency_key(self, cur, idempotency_key: str):
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            return None
        await cur.execute(
            """
            select
                report_id,
                report_type,
                title,
                scope_type,
                scope_key,
                project_ids,
                generated_by,
                generated_at,
                snapshot_version,
                source_snapshot_versions,
                payload
            from business_report_snapshots
            where idempotency_key = %s
            """,
            (clean_key,),
        )
        return await cur.fetchone()

    def _report_snapshot_response_from_row(self, row) -> ReportSnapshotResponse:
        return ReportSnapshotResponse(
            report_id=str(row["report_id"]),
            report_type=str(row["report_type"]),  # type: ignore[arg-type]
            title=str(row["title"] or ""),
            snapshot_version=str(row["snapshot_version"] or ""),
            generated_at=str(row["generated_at"] or ""),
            generated_by=str(row["generated_by"] or ""),
            scope_type=str(row["scope_type"] or "project"),
            scope_key=str(row["scope_key"] or ""),
            project_ids=[str(pid) for pid in (row["project_ids"] or [])],
            source_snapshot_versions={
                str(key): str(value)
                for key, value in dict(row["source_snapshot_versions"] or {}).items()
            },
            payload=dict(row["payload"] or {}),
        )

    async def create_report_snapshot(
        self,
        body: ReportSnapshotCreateRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ReportSnapshotResponse:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb

        generated_by = str(user.display_name or user.user_id or "").strip() or user.user_id
        generated_at = _report_generated_at(body)
        snapshot_version = _report_snapshot_version(
            body,
            generated_by=generated_by,
            generated_at=generated_at,
        )
        idempotency_key = str(body.idempotency_key or body.client_snapshot_id or "").strip()
        report_id = uuid.uuid4().hex
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                existing = await self._report_by_idempotency_key(cur, idempotency_key)
                if existing is not None:
                    return self._report_snapshot_response_from_row(existing)
                await cur.execute(
                    """
                    insert into business_report_snapshots(
                        report_id,
                        client_snapshot_id,
                        actor_session_id,
                        idempotency_key,
                        report_type,
                        title,
                        scope_type,
                        scope_key,
                        project_ids,
                        generated_by,
                        generated_at,
                        snapshot_version,
                        source_snapshot_versions,
                        payload,
                        operation_id,
                        diagnostics_id
                    )
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        report_id,
                        str(body.client_snapshot_id or idempotency_key).strip(),
                        str(body.actor_session_id or "").strip(),
                        idempotency_key,
                        body.report_type,
                        body.title,
                        body.scope_type,
                        body.scope_key,
                        Jsonb([str(pid) for pid in body.project_ids if str(pid)]),
                        generated_by,
                        generated_at,
                        snapshot_version,
                        Jsonb(
                            {
                                str(key): str(value)
                                for key, value in body.source_snapshot_versions.items()
                            }
                        ),
                        Jsonb(dict(body.payload or {})),
                        operation_id,
                        diagnostics_id,
                    ),
                )
        return ReportSnapshotResponse(
            report_id=report_id,
            report_type=body.report_type,
            title=str(body.title or ""),
            snapshot_version=snapshot_version,
            generated_at=generated_at,
            generated_by=generated_by,
            scope_type=str(body.scope_type or "project"),
            scope_key=str(body.scope_key or ""),
            project_ids=[str(pid) for pid in body.project_ids if str(pid)],
            source_snapshot_versions={
                str(key): str(value) for key, value in body.source_snapshot_versions.items()
            },
            payload=dict(body.payload or {}),
        )

    async def get_report_snapshot(
        self,
        report_id: str,
        *,
        user: UserContext,
    ) -> ReportSnapshotResponse:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select
                        report_id,
                        report_type,
                        title,
                        scope_type,
                        scope_key,
                        project_ids,
                        generated_by,
                        generated_at,
                        snapshot_version,
                        source_snapshot_versions,
                        payload
                    from business_report_snapshots
                    where report_id = %s
                    """,
                    (str(report_id),),
                )
                row = await cur.fetchone()
        if row is None:
            raise ReportSnapshotNotFound(str(report_id))
        return ReportSnapshotResponse(
            report_id=str(row["report_id"]),
            report_type=str(row["report_type"]),  # type: ignore[arg-type]
            title=str(row["title"] or ""),
            snapshot_version=str(row["snapshot_version"] or ""),
            generated_at=str(row["generated_at"] or ""),
            generated_by=str(row["generated_by"] or ""),
            scope_type=str(row["scope_type"] or "project"),
            scope_key=str(row["scope_key"] or ""),
            project_ids=[str(pid) for pid in (row["project_ids"] or [])],
            source_snapshot_versions={
                str(key): str(value)
                for key, value in dict(row["source_snapshot_versions"] or {}).items()
            },
            payload=dict(row["payload"] or {}),
        )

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
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb

        clauses: list[str] = []
        params: list[object] = []
        if report_type:
            clauses.append("report_type = %s")
            params.append(str(report_type))
        if scope_type:
            clauses.append("scope_type = %s")
            params.append(str(scope_type))
        if scope_key:
            clauses.append("scope_key = %s")
            params.append(str(scope_key))
        clean_project_ids = [
            str(project_id) for project_id in project_ids if str(project_id).strip()
        ]
        if clean_project_ids:
            clauses.append("project_ids @> %s")
            params.append(Jsonb(clean_project_ids))
        bounded_limit = max(1, min(int(limit or 50), 200))
        bounded_offset = max(0, int(offset or 0))
        where_sql = f"where {' and '.join(clauses)}" if clauses else ""
        query = f"""
            select
                report_id,
                report_type,
                title,
                scope_type,
                scope_key,
                project_ids,
                generated_by,
                generated_at,
                snapshot_version,
                source_snapshot_versions
            from business_report_snapshots
            {where_sql}
            order by created_at desc, report_id desc
            limit %s
            offset %s
        """
        params.extend([bounded_limit + 1, bounded_offset])
        conn = await AsyncConnection.connect(self._dsn, row_factory=dict_row)
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(query, params)
                rows = await cur.fetchall()
        items: list[ReportSnapshotSummary] = []
        for row in rows:
            stored_project_ids = tuple(str(pid) for pid in (row["project_ids"] or []))
            if not _user_can_access_report(stored_project_ids, user):
                continue
            items.append(
                _report_summary(
                    StoredReportSnapshot(
                        report_id=str(row["report_id"]),
                        report_type=str(row["report_type"]),
                        title=str(row["title"] or ""),
                        snapshot_version=str(row["snapshot_version"] or ""),
                        generated_at=str(row["generated_at"] or ""),
                        generated_by=str(row["generated_by"] or ""),
                        scope_type=str(row["scope_type"] or "project"),
                        scope_key=str(row["scope_key"] or ""),
                        project_ids=stored_project_ids,
                        source_snapshot_versions={
                            str(key): str(value)
                            for key, value in dict(row["source_snapshot_versions"] or {}).items()
                        },
                        payload={},
                    )
                )
            )
        return ReportSnapshotListResponse(
            items=items[:bounded_limit],
            limit=bounded_limit,
            offset=bounded_offset,
            has_more=len(rows) > bounded_limit,
        )


def _flow_text(value: object) -> str:
    return str(value or "").strip()


def _flow_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _flow_float(value: object, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _flow_raw_json_payload(raw_json: object, fallback_row: dict[str, object]) -> dict[str, object]:
    if isinstance(raw_json, dict):
        return dict(raw_json)
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            return {"raw_text": raw_json}
        if isinstance(data, dict):
            return data
        return {"raw_value": data}
    return dict(fallback_row)


def _compute_job_summary(row) -> ComputeJobSummary:
    return ComputeJobSummary(
        job_id=str(row["job_id"] or ""),
        audit_id=str(row["audit_id"] or ""),
        operation_id=str(row["operation_id"] or ""),
        diagnostics_id=str(row["diagnostics_id"] or ""),
        job_type=str(row["job_type"] or ""),
        status=str(row["status"] or "queued"),  # type: ignore[arg-type]
        cache_scopes=[str(item) for item in (row["cache_scopes"] or []) if str(item or "").strip()],
        project_ids=[str(item) for item in (row["project_ids"] or []) if str(item or "").strip()],
        source_key=str(row["source_key"] or ""),
        source_batch_id=str(row["source_batch_id"] or ""),
        source_detail=str(row["source_detail"] or ""),
        rows_imported=int(row["rows_imported"] or 0),
        rows_skipped=int(row["rows_skipped"] or 0),
        created_at=str(row["created_at"] or ""),
    )

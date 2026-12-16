"""Postgres-backed business repository.

This implementation is intentionally small and transaction-first. It keeps one
revision row per business entity key, writes an audit row, then enqueues the
compute jobs derived from the impact graph in the same transaction.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal

from .ai_analysis_jobs import (
    APPLY_AI_COST_ANALYSIS_JOB_TYPE,
    ApplyAiCostAnalysisRequestError,
    validate_apply_ai_request_payload,
)
from .compute_projection_jobs import run_compute_projection_jobs
from .cost_code_projection_jobs import (
    cost_code_dictionary_snapshot,
    flow_projection_authority_snapshot,
)
from .job_control import PostgresJobRuntimeControl
from .jobs import KNOWN_JOB_TYPES
from .models import (
    ClientDiagnosticItem,
    ClientDiagnosticListResponse,
    ClientDiagnosticRequest,
    ClientDiagnosticResponse,
    ComputeJobListResponse,
    ComputeJobResponse,
    ComputeJobRunResponse,
    ComputeJobStartRequest,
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
    ReportSnapshotSummary,
    SourceImportRequest,
    SourceImportResponse,
    SourceMetaRecord,
    UserContext,
)
from .permissions import PermissionRule
from .postgres_bulk import _copy_source_import_rows, execute_values
from .postgres_mutations import apply_typed_mutation, read_authoritative_mutation
from .postgres_pool import AsyncPostgresPool
from .ramp_reconciliation import (
    RampReconciliationError,
    build_ramp_authoritative_readback,
    scale_manual_leaf_amounts,
    verify_ramp_reconciliation_plan,
)
from .repository import (
    RAMP_RECEIPT_APPLIED,
    RAMP_RECEIPT_AUDIT_ONLY,
    ComputeJobNotFound,
    MutationRejected,
    ReportSnapshotNotFound,
    RevisionConflict,
    StoredReportSnapshot,
    UnknownImpact,
    _assert_idempotent_replay_matches,
    _assert_idempotent_request_matches,
    _entity_key,
    _expected_revision_value,
    _expected_revisions,
    _job_project_ids,
    _job_source_scope,
    _ramp_preview_payload,
    _ramp_repository_plan,
    _report_generated_at,
    _report_snapshot_version,
    _report_summary,
    _source_import_payload_with_response,
    _source_import_request_payload,
    _source_import_response_from_payload,
    _source_meta_record,
    _stored_source_import_request_payload,
    _trusted_compute_job_project_ids,
    _user_can_access_compute_job,
    _user_can_access_report,
    _user_can_cancel_compute_job,
    _user_can_observe_compute_job,
    _validate_typed_mutation_revision_contract,
)
from .source_identity import (
    RAMP_IDENTITY_VERSION,
    SOURCE_RAMP,
    record_id_for_key,
)
from .source_import_changes import (
    FLOW_TRANSACTION_COLUMNS,
    _flow_float,
    _flow_int,
    _flow_raw_json_payload,
    _flow_text,
    plan_source_import_changes,
)


def _authoritative_json_dump(value: object) -> str:
    """Encode PostgreSQL scalar values before writing the JSONB audit snapshot."""

    def default(item: object) -> str:
        if isinstance(item, (date, datetime)):
            return item.isoformat()
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, uuid.UUID):
            return str(item)
        if isinstance(item, bytes):
            return base64.b64encode(item).decode("ascii")
        raise TypeError(f"unsupported authoritative JSON value: {type(item).__name__}")

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=default)


def _normalize_authoritative_snapshot(value: object) -> dict[str, object]:
    """Keep first-write and idempotent-replay audit snapshots type-identical."""
    normalized = json.loads(_authoritative_json_dump(value))
    if not isinstance(normalized, dict):
        raise TypeError("authoritative mutation snapshot must be a JSON object")
    return normalized


def _authoritative_content_hash(value: object) -> str:
    import hashlib

    return hashlib.sha256(_authoritative_json_dump(value).encode("utf-8")).hexdigest()


def _source_snapshot_content_hash(rows: object) -> str:
    """Hash stable source identity/content, excluding import receipt metadata."""

    if not isinstance(rows, (list, tuple)):
        raise TypeError("source snapshot rows must be a sequence")
    identity: list[dict[str, str]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            raise TypeError("source snapshot row must be a mapping")
        record_key = str(raw.get("record_key") or "").strip()
        content_hash = str(raw.get("canonical_content_hash") or "").strip()
        if not record_key or not content_hash:
            raise ValueError("source snapshot identity/content hash is required")
        identity.append(
            {
                "record_key": record_key,
                "canonical_content_hash": content_hash,
            }
        )
    identity.sort(key=lambda row: row["record_key"])
    return _authoritative_content_hash(identity)


def _json_mapping(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        if isinstance(parsed, dict):
            return dict(parsed)
    return {}


async def retire_ramp_vendor_results(cur, *, org_id, record_keys, revision):
    """Drop only obsolete projections bound to the same complete-form retirement."""
    await cur.execute(
        """delete from business_vendor_resolution_rows v
           using source_transactions s
           where s.org_id=%s and s.source_key=%s and s.record_key=any(%s::text[])
             and s.is_deleted=1 and s.revision=%s
             and s.retirement_reason='complete_form_omission'
             and (v.org_id,v.source_key,v.record_key)=(s.org_id,s.source_key,s.record_key)""",
        (org_id, SOURCE_RAMP, record_keys, revision),
    )


def _ramp_canonical_fields(row: dict[str, object]) -> dict[str, object]:
    raw_json = _json_mapping(row.get("raw_json"))
    for candidate in (
        row.get("canonical_fields"),
        raw_json.get("canonical_fields"),
        raw_json.get("canonical"),
    ):
        if isinstance(candidate, dict):
            return dict(candidate)
    return {
        key: row.get(key)
        for key in (
            "amount",
            "desc_project",
            "desc_reason",
            "desc_details",
            "desc_cost_code",
            "sw_cost_code",
            "payer",
            "payee",
            "url",
        )
    }


def _ramp_plan_receipt(plan: dict[str, object]) -> dict[str, object]:
    return {
        "identity_version": str(plan.get("identity_version") or ""),
        "form_key": str(plan.get("form_key") or ""),
        "input_row_count": int(plan.get("input_row_count") or 0),
        "confirm_allowed": bool(plan.get("confirm_allowed")),
        "business_changed": bool(plan.get("business_changed")),
        "counts": dict(plan.get("counts") or {}),
        "ambiguous_matches": list(plan.get("ambiguous_matches") or []),
        "resolved_ambiguities": list(
            plan.get("resolved_ambiguities") or []
        ),
        "duplicate_multiset": list(plan.get("duplicate_multiset") or []),
        "manual_overlay_impacts": list(
            plan.get("manual_overlay_impacts") or []
        ),
        "raw_multiset_hash": str(plan.get("raw_multiset_hash") or ""),
        "canonical_multiset_hash": str(
            plan.get("canonical_multiset_hash") or ""
        ),
        "legacy_migration": bool(plan.get("legacy_migration")),
        "source_revision": int(plan.get("source_revision") or 0),
        "affected_record_keys": list(
            plan.get("affected_record_keys") or []
        ),
        "manual_overlay_hashes": list(
            plan.get("manual_overlay_hashes") or []
        ),
        "reconciliation_plan_hash": str(
            plan.get("reconciliation_plan_hash") or ""
        ),
        "preview_reconciliation_plan_hash": str(
            plan.get("preview_reconciliation_plan_hash") or ""
        ),
    }


def _ramp_file_sha256(body: SourceImportRequest) -> str:
    direct = str(getattr(body, "file_sha256", "") or "").strip()
    if direct:
        return direct
    extra = getattr(body, "model_extra", None)
    if isinstance(extra, dict):
        return str(extra.get("file_sha256") or "").strip()
    return ""


async def _load_ramp_repository_rows(
    cur,
    *,
    lock_manual_rows: bool = False,
) -> list[dict[str, object]]:
    source_row_lock = " for update" if lock_manual_rows else ""
    await cur.execute(
        """
        select source_key,record_key,source_form_key,identity_version,
          transaction_parent_hash,canonical_fingerprint,occurrence_ordinal,
          raw_row_hash,canonical_content_hash,retirement_reason,amount,url,
          desc_project,desc_reason,desc_details,desc_cost_code,sw_cost_code,
          payer,payee,source_record_id,raw_json,is_deleted
        from source_transactions
        where source_key=%s
        order by record_key"""
        + source_row_lock,
        (SOURCE_RAMP,),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if not rows:
        return []

    record_keys = [
        str(row.get("record_key") or "").strip()
        for row in rows
        if str(row.get("record_key") or "").strip()
    ]
    record_id_by_key = {
        record_key: record_id_for_key(record_key) for record_key in record_keys
    }
    key_by_record_id = {
        record_id: record_key for record_key, record_id in record_id_by_key.items()
    }
    record_ids = sorted(key_by_record_id)

    manual_row_lock = " for update" if lock_manual_rows else ""
    await cur.execute(
        """select row_id,record_id,record_key,parent_row_id,sort_order,
          split_amount,is_user_modified
        from split_rows
        where org_id='local' and coalesce(is_deleted,0)=0
          and (record_key=any(%s::text[]) or record_id=any(%s::bigint[]))
        order by record_id,sort_order,row_id"""
        + manual_row_lock,
        (record_keys, record_ids),
    )
    split_by_key: dict[str, list[dict[str, object]]] = {}
    manual_split_keys: set[str] = set()
    for raw in await cur.fetchall():
        item = dict(raw)
        record_key = str(item.get("record_key") or "").strip()
        if not record_key:
            record_key = key_by_record_id.get(
                int(item.get("record_id") or 0), ""
            )
        if not record_key:
            continue
        split_by_key.setdefault(record_key, []).append(item)
        if bool(item.get("is_user_modified")):
            manual_split_keys.add(record_key)

    cell_state_row_lock = " for update" if lock_manual_rows else ""
    await cur.execute(
        """select record_id,"column",value,source,updated_at,is_user_modified
        from cell_state
        where org_id='local' and coalesce(is_deleted,0)=0
          and coalesce(is_user_modified,0)=1
          and record_id=any(%s::bigint[])
        order by record_id,"column" """
        + cell_state_row_lock,
        (record_ids,),
    )
    cell_by_key: dict[str, list[dict[str, object]]] = {}
    for raw in await cur.fetchall():
        item = dict(raw)
        record_key = key_by_record_id.get(
            int(item.get("record_id") or 0), ""
        )
        if record_key:
            cell_by_key.setdefault(record_key, []).append(item)

    await cur.execute(
        """select 'audit' as history_kind,source_key,reference_key,payload,
          key_amount,migrated_at
        from business_audit_history
        where reference_key=any(%s::text[])
        union all
        select 'adjustment' as history_kind,source_key,reference_key,payload,
          key_amount,migrated_at
        from business_adjustment_history
        where reference_key=any(%s::text[])
        union all
        select 'conflict' as history_kind,source_key,reference_key,payload,
          key_amount,migrated_at
        from business_conflict_history
        where reference_key=any(%s::text[])
        order by reference_key,history_kind,source_key""",
        (record_keys, record_keys, record_keys),
    )
    history_by_key: dict[str, list[dict[str, object]]] = {}
    for raw in await cur.fetchall():
        item = dict(raw)
        record_key = str(item.get("reference_key") or "").strip()
        if record_key:
            history_by_key.setdefault(record_key, []).append(item)

    for row in rows:
        record_key = str(row.get("record_key") or "").strip()
        manual_rows = (
            split_by_key.get(record_key, [])
            if record_key in manual_split_keys
            else []
        )
        cell_rows = cell_by_key.get(record_key, [])
        history_rows = history_by_key.get(record_key, [])
        overlay = {
            "split_rows": manual_rows,
            "cell_state": cell_rows,
            "adjustment_history": history_rows,
        }
        has_overlay = bool(manual_rows or cell_rows or history_rows)
        row["canonical_fields"] = _ramp_canonical_fields(row)
        row["has_manual_overlay"] = has_overlay
        row["manual_rows"] = manual_rows
        row["manual_leaves"] = _ramp_manual_leaves(row)
        row["has_manual_amount_tree"] = bool(row["manual_leaves"])
        row["manual_overlay_hash"] = (
            _authoritative_content_hash(overlay) if has_overlay else ""
        )
    return rows


def _ramp_manual_leaves(
    row: dict[str, object],
) -> list[dict[str, object]]:
    manual_rows = [
        dict(item) for item in list(row.get("manual_rows") or [])
    ]
    parent_ids = {
        str(item.get("parent_row_id") or "").strip()
        for item in manual_rows
        if str(item.get("parent_row_id") or "").strip()
    }
    return [
        {
            "row_id": str(item.get("row_id") or ""),
            "sort_order": int(item.get("sort_order") or 0),
            "amount": item.get("split_amount"),
        }
        for item in manual_rows
        if str(item.get("row_id") or "") not in parent_ids
    ]


def _ramp_authoritative_raw_json(
    *,
    import_row: dict[str, object],
    record_key: str,
    occurrence_ordinal: int,
    form_key: str,
) -> dict[str, object]:
    raw_json = _flow_raw_json_payload(
        import_row.get("raw_json"), import_row
    )
    raw_json.update(
        {
            "canonical_fields": dict(
                import_row.get("canonical_fields") or {}
            ),
            "form_key": form_key,
            "source_form_key": form_key,
            "identity_version": RAMP_IDENTITY_VERSION,
            "transaction_parent_hash": str(
                import_row.get("transaction_parent_hash") or ""
            ),
            "canonical_fingerprint": str(
                import_row.get("canonical_fingerprint") or ""
            ),
            "occurrence_ordinal": int(occurrence_ordinal),
            "record_key": record_key,
            "record_key_provisional": False,
            "identity_authority": "postgresql_reconciliation",
            "raw_row_hash": str(import_row.get("raw_row_hash") or ""),
            "canonical_content_hash": str(
                import_row.get("canonical_content_hash") or ""
            ),
        }
    )
    return raw_json


async def _update_ramp_raw_audit(
    cur,
    *,
    import_row: dict[str, object],
    record_key: str,
    occurrence_ordinal: int,
    form_key: str,
) -> None:
    from psycopg.types.json import Jsonb

    raw_json = _ramp_authoritative_raw_json(
        import_row=import_row,
        record_key=record_key,
        occurrence_ordinal=occurrence_ordinal,
        form_key=form_key,
    )
    await cur.execute(
        """update source_transactions set raw_json=%s,raw_row_hash=%s,canonical_content_hash=%s
        where source_key=%s and record_key=%s""",
        (
            Jsonb(raw_json),
            str(import_row.get("raw_row_hash") or ""),
            str(import_row["canonical_content_hash"]),
            SOURCE_RAMP,
            record_key,
        ),
    )


async def _upsert_ramp_source_row(
    cur,
    *,
    import_row: dict[str, object],
    record_key: str,
    occurrence_ordinal: int,
    form_key: str,
    source_batch_id: str,
    revision: int,
    current_ts: float,
) -> None:
    from psycopg.types.json import Jsonb

    normalized = {
        name: import_row.get(name) for name in FLOW_TRANSACTION_COLUMNS
    }
    normalized["record_key"] = record_key
    normalized["source_key"] = SOURCE_RAMP
    normalized["updated_at"] = normalized.get("updated_at") or current_ts
    normalized["imported_at"] = normalized.get("imported_at") or current_ts
    raw_json = _ramp_authoritative_raw_json(
        import_row={
            **import_row,
            "raw_json": normalized.get("raw_json"),
        },
        record_key=record_key,
        occurrence_ordinal=occurrence_ordinal,
        form_key=form_key,
    )
    await cur.execute(
        """
        insert into source_transactions(
          source_key,record_key,flow_type,request_no,status,desc_project,
          has_attachment,url,attachment_count,desc_reason,desc_details,
          desc_cost_code,sw_cost_code,payer,payee,amount,flow_split_amount,
          sw_split_amount,d_door_numbers,fg_door_numbers,desc_project_addr,
          sw_project_addr,split_row_type,split_basis,remark,
          source_artifact_path,source_sheet,source_row,source_record_id,
          imported_at,updated_at,raw_json,source_batch_id,revision,
          source_form_key,identity_version,transaction_parent_hash,
          canonical_fingerprint,occurrence_ordinal,raw_row_hash,
          canonical_content_hash,retirement_reason,is_deleted,deleted_at
        ) values (
          %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
          %s,%s,%s,%s,%s,'',0,null
        )
        on conflict(source_key,record_key) do update set
          flow_type=excluded.flow_type,request_no=excluded.request_no,
          status=excluded.status,desc_project=excluded.desc_project,
          has_attachment=excluded.has_attachment,url=excluded.url,
          attachment_count=excluded.attachment_count,
          desc_reason=excluded.desc_reason,desc_details=excluded.desc_details,
          desc_cost_code=excluded.desc_cost_code,
          sw_cost_code=excluded.sw_cost_code,payer=excluded.payer,
          payee=excluded.payee,amount=excluded.amount,
          flow_split_amount=excluded.flow_split_amount,
          sw_split_amount=excluded.sw_split_amount,
          d_door_numbers=excluded.d_door_numbers,
          fg_door_numbers=excluded.fg_door_numbers,
          desc_project_addr=excluded.desc_project_addr,
          sw_project_addr=excluded.sw_project_addr,
          split_row_type=excluded.split_row_type,
          split_basis=excluded.split_basis,remark=excluded.remark,
          source_artifact_path=excluded.source_artifact_path,
          source_sheet=excluded.source_sheet,source_row=excluded.source_row,
          source_record_id=excluded.source_record_id,
          imported_at=excluded.imported_at,updated_at=excluded.updated_at,
          raw_json=excluded.raw_json,source_batch_id=excluded.source_batch_id,
          revision=excluded.revision,
          source_form_key=excluded.source_form_key,
          identity_version=excluded.identity_version,
          transaction_parent_hash=excluded.transaction_parent_hash,
          canonical_fingerprint=excluded.canonical_fingerprint,
          occurrence_ordinal=excluded.occurrence_ordinal,
          raw_row_hash=excluded.raw_row_hash,
          canonical_content_hash=excluded.canonical_content_hash,
          retirement_reason='',is_deleted=0,deleted_at=null
        """,
        (
            SOURCE_RAMP,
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
            str(record_id_for_key(record_key)),
            _flow_float(normalized.get("imported_at"), current_ts),
            _flow_float(normalized.get("updated_at"), current_ts),
            Jsonb(raw_json),
            source_batch_id,
            revision,
            form_key,
            RAMP_IDENTITY_VERSION,
            str(import_row.get("transaction_parent_hash") or ""),
            str(import_row.get("canonical_fingerprint") or ""),
            int(occurrence_ordinal),
            str(import_row.get("raw_row_hash") or ""),
            str(import_row.get("canonical_content_hash") or ""),
        ),
    )


async def _migrate_ramp_record_identity(
    cur,
    *,
    old_record_key: str,
    new_record_key: str,
) -> None:
    old_record_id = record_id_for_key(old_record_key)
    new_record_id = record_id_for_key(new_record_key)
    await cur.execute(
        """update source_transactions set record_key=%s
        where source_key=%s and record_key=%s""",
        (new_record_key, SOURCE_RAMP, old_record_key),
    )
    await cur.execute(
        """update split_rows
        set record_key=%s,record_id=%s,revision=revision+1,
          updated_at=extract(epoch from now())
        where org_id='local'
          and (record_key=%s or record_id=%s)""",
        (new_record_key, new_record_id, old_record_key, old_record_id),
    )
    await cur.execute(
        """update cell_state
        set record_id=%s,revision=revision+1,updated_at=extract(epoch from now())
        where org_id='local' and record_id=%s""",
        (new_record_id, old_record_id),
    )
    for history_table in (
        "business_audit_history",
        "business_adjustment_history",
        "business_conflict_history",
    ):
        await cur.execute(
            f"""update {history_table} set reference_key=%s
            where reference_key=%s""",
            (new_record_key, old_record_key),
        )


async def _apply_manual_amount_rebase(
    cur,
    *,
    existing_row: dict[str, object],
    incoming_row: dict[str, object],
    record_key: str,
    expected_plan: dict[str, object],
) -> dict[str, object]:
    result = scale_manual_leaf_amounts(
        old_amount=existing_row.get("amount"),
        new_amount=incoming_row.get("amount"),
        leaves=_ramp_manual_leaves(existing_row),
    )
    if result != expected_plan:
        raise RampReconciliationError(
            "ramp_reconciliation_stale_preview"
        )
    record_id = record_id_for_key(record_key)
    for leaf in list(result["leaves"]):
        item = dict(leaf)
        await cur.execute(
            """update split_rows set split_amount=%s,
              updated_at=extract(epoch from now()),revision=revision+1
            where org_id='local' and row_id=%s
              and (record_key=%s or record_id=%s)
              and coalesce(is_deleted,0)=0""",
            (
                Decimal(str(item["new_amount"])),
                str(item["row_id"]),
                record_key,
                record_id,
            ),
        )
        if int(getattr(cur, "rowcount", -1)) != 1:
            raise RampReconciliationError(
                "ramp_manual_amount_rebase_row_missing"
            )
    return {"record_key": record_key, **result}


def _event_scope_key(body: MutationDryRunRequest) -> str:
    payload = body.payload if isinstance(body.payload, dict) else {}
    project_id = str(
        payload.get("project_id")
        or payload.get("project_uid")
        or (body.entity_id if body.entity_type.startswith("project_") else "")
        or ""
    ).strip()
    return project_id if project_id else "__org__"


async def _persist_source_success(cur, *, source_key: str, source_detail: str, rows_imported: int, conflict_count: int = 0):
    """The database clock records successful completion, including unchanged imports."""
    await cur.execute(
        """insert into business_source_metadata(source_key,updated_at,status,detail,excel_path)
        values (%s,case when %s then 0 else extract(epoch from clock_timestamp()) end,%s,%s,%s)
        on conflict(source_key) do update set
          updated_at=case when excluded.status='conflict' then business_source_metadata.updated_at else excluded.updated_at end,
          status=excluded.status,detail=excluded.detail,
          excel_path=excluded.excel_path,revision=business_source_metadata.revision+1,
          is_deleted=0,deleted_at=null
        returning source_key,updated_at,status,detail,excel_path,revision""",
        (source_key, bool(conflict_count), "conflict" if conflict_count else "success",
         f"{conflict_count} Lark parent conflicts retained; {rows_imported} accepted" if conflict_count
         else f"imported {rows_imported} source rows", source_detail),
    )
    row = await cur.fetchone()
    return SourceMetaRecord(**{key: row[key] for key in (
        "source_key", "updated_at", "status", "detail", "excel_path")}), int(row["revision"])


def _source_success_values(meta: SourceMetaRecord, revision: int) -> dict[str, object]:
    return {"source_key": meta.source_key, "updated_at": meta.updated_at,
            "status": meta.status, "revision": int(revision)}


async def _append_change_event(
    cur,
    *,
    body: MutationDryRunRequest,
    user: UserContext,
    audit_id: str,
    operation_id: str,
    diagnostics_id: str,
    revision: int,
    authoritative: dict[str, object],
    content_hash: str,
    scope_key: str | None = None,
) -> int:
    from psycopg.types.json import Jsonb

    event_id = uuid.uuid4().hex
    # Scope/redact only the event envelope. The original snapshot has already
    # been persisted for idempotent replay and must also remain the first ACK.
    authoritative = dict(authoritative)
    invalidation = dict(authoritative.get("invalidation") or {})
    if body.entity_type == "financial_ledger":
        # SSE carries a revision signal, never imported bank/payment details.
        authoritative = {key: authoritative.get(key) for key in
                         ("project_id", "revision", "version_id", "financial_changed")}
    if body.entity_type in {"contract_ledger", "contract_ledger_line"}:
        # Cross-project movement invalidates both surfaces without revealing
        # the destination contract's contents to the former project's readers.
        authoritative = {"id": body.entity_id, "revision": revision,
                         "is_deleted": bool(authoritative.get("is_deleted"))}
        content_hash = _authoritative_content_hash(authoritative)
    if body.entity_type == "split_row":
        # One flow can have leaves in several projects. Legacy invalidations
        # and staged deltas must both be restricted to this event's project.
        delta = authoritative.get("committed_delta")
        authoritative = {"row_id": body.entity_id, "revision": revision,
                         "is_deleted": bool(authoritative.get("is_deleted"))}
        if isinstance(delta, dict) and scope_key in delta.get("projects", {}):
            project_delta = dict(delta["projects"][scope_key])
            if project_delta.get("deleted_leaf_ids"):
                # The initiating ACK may name both authorized projects. A
                # former-project subscriber must not learn destination IDs
                # from shared source membership. Without this source patch,
                # complete project candidate activation still revalidates.
                project_delta.pop("source_record", None)
            authoritative["committed_delta"] = {**delta, "projects": {scope_key: project_delta}}
        content_hash = _authoritative_content_hash(authoritative)
    if invalidation:
        visible_scope = scope_key if scope_key is not None else _event_scope_key(body)
        authoritative["invalidation"] = ({"global": bool(invalidation.get("global")), "project_ids": [visible_scope]}
                                         if visible_scope and visible_scope != "__org__" else invalidation)
    content_hash = _authoritative_content_hash(authoritative)
    await cur.execute(
        """
        insert into business_change_events(
            event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,
            operation,entity_type,entity_id,field_key,revision_scope,revision,
            actor_id,actor_display_name,authoritative_result,content_hash,is_deleted
        ) values (%s,'local',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        returning event_sequence
        """,
        (
            event_id,
            scope_key if scope_key is not None else _event_scope_key(body),
            audit_id,
            operation_id,
            diagnostics_id,
            body.operation,
            body.entity_type,
            str(body.entity_id or ""),
            str(body.field_key or body.payload.get("field_key") or ""),
            str(body.revision_scope or "row"),
            int(revision),
            user.user_id,
            str(user.display_name or user.user_id),
            Jsonb(authoritative),
            content_hash,
            body.operation in {"delete", "soft_delete", "hard_delete"},
        ),
    )
    row = await cur.fetchone()
    event_sequence = int(row["event_sequence"] if row else 0)
    await cur.execute("select pg_notify('costflow_business_events', %s)", (str(event_sequence),))
    return event_sequence


async def _event_sequence_for_audit(cur, audit_id: str) -> int:
    await cur.execute(
        "select max(event_sequence) as event_sequence from ("
        "select event_sequence from business_mutation_event_receipts where audit_id=%s union all "
        "select event.event_sequence from business_change_events event join business_mutations mutation "
        "on mutation.audit_id=event.audit_id and mutation.operation=event.operation "
        "and mutation.entity_type=event.entity_type and mutation.revision=event.revision "
        "where event.audit_id=%s) receipts",
        (audit_id, audit_id),
    )
    row = await cur.fetchone()
    return int((row or {}).get("event_sequence") or 0)


async def _derive_mutation_job_scope(
    cur,
    *,
    body: MutationDryRunRequest,
    authoritative: dict[str, object],
) -> tuple[list[str], dict[str, object]]:
    """Freeze the exact source records affected by project authority mutations."""
    project_ids = list(_job_project_ids(body))
    entity_type = str(body.entity_type or "").strip()
    if entity_type == "financial_ledger" and body.payload.get("decision_protocol"):
        row_ids = [item["row_id"] for item in (authoritative.get("import_context") or {}).get("leaf_changes", [])]
        await cur.execute("select distinct source_key,record_key from business_flow_projection_leaf_rows "
                          "where org_id=%s and row_id=any(%s::text[]) order by source_key,record_key", ("local", row_ids))
        return project_ids, {"source_records": [dict(row) for row in await cur.fetchall()]}
    if entity_type == "cost_code_dict":
        return project_ids, {
            "cost_code_dictionary": await cost_code_dictionary_snapshot(cur),
            "flow_projection_authority": await flow_projection_authority_snapshot(cur),
        }
    if entity_type in {"vendor_resolution_override", "flow_amount_override"}:
        raw_records = authoritative.get("source_records")
        records = (
            sorted(_source_record_pairs(raw_records))
            if isinstance(raw_records, list)
            else []
        )
        raw_projects = authoritative.get("project_ids")
        if isinstance(raw_projects, list):
            project_ids.extend(str(value or "").strip() for value in raw_projects)
        return _ordered_unique(project_ids), {
            "source_records": [
                {"source_key": source_key, "record_key": record_key}
                for source_key, record_key in records
            ]
        }
    if entity_type == "contract_vendor_resolution_override":
        raw_projects = authoritative.get("project_ids")
        if isinstance(raw_projects, (list, tuple)):
            # Scope jobs from the committed contract + line authority.  The
            # client snapshot remains a useful hint, but cannot omit a project
            # from the recalculation fan-out.
            project_ids.extend(str(value or "").strip() for value in raw_projects)
        return _ordered_unique(project_ids), {}
    if entity_type in {"split_row", "cell_state", "contract_row_override"}:
        project_ids = list(_job_project_ids(body)) if entity_type == "contract_row_override" else []
        row_id = str(body.entity_id or "").strip()
        record_id = -1
        if entity_type == "cell_state":
            from .postgres_mutations import _cell_state_identity

            record_id = _cell_state_identity(body)[0]
            row_id = ""
        await cur.execute(
            """with records as (
              select record_id,record_key from split_rows where org_id='local' and (row_id=%s or record_id=%s)
              union select record_id,record_key from business_flow_projection_leaf_rows where org_id='local' and (row_id=%s or record_id=%s)
            ), affected as (
              select source.source_key,source.record_key,input.recognized_project_id as project_id
              from records join split_rows input on input.org_id='local' and input.record_id=records.record_id
              join source_transactions source on source.org_id=input.org_id
                and source.record_key=coalesce(nullif(input.record_key,''),nullif(records.record_key,''))
              union select leaf.source_key,leaf.record_key,leaf.recognized_project_id
              from records join business_flow_projection_leaf_rows leaf on leaf.org_id='local' and leaf.record_id=records.record_id
            ) select distinct source_key,record_key,project_id from affected order by source_key,record_key,project_id""",
            (row_id, record_id, row_id, record_id),
        )
        leaf_rows = [dict(row) for row in await cur.fetchall()]
        if entity_type != "contract_row_override":
            project_ids.extend(
                str(value or "").strip()
                for value in (
                    authoritative.get("recognized_project_id"),
                    *(row.get("project_id") for row in leaf_rows),
                )
            )
        records = sorted(_source_record_pairs(leaf_rows))
        return sorted(set(_ordered_unique(project_ids))), {
            "source_records": [
                {"source_key": source_key, "record_key": record_key}
                for source_key, record_key in records
            ]
        }
    if (entity_type == "project_profile"
            and body.payload.get("field_key") in {"show_in_cost_summary", "cost_owner"}):
        # A child's current projections can still live under the parent. Recover
        # both sides using the same hidden UIDs as the recognition candidate set.
        from .flow_contract_scope import accounting_family
        family = sorted(set(project_ids) | await accounting_family(cur,body.entity_id))
        await cur.execute("""select distinct source_key,record_key from business_flow_projection_leaf_rows
            where org_id='local' and recognized_project_id=any(%s::text[]) order by source_key,record_key""",
            (family,))
        return family, {"source_records": [dict(r) for r in await cur.fetchall()]}
    if entity_type not in {"project_mapping", "project_master"}:
        return project_ids, {}

    records: set[tuple[str, str]] = set()
    if entity_type == "project_mapping":
        raw_records = authoritative.get("affected_sources")
        if isinstance(raw_records, list):
            records.update(_source_record_pairs(raw_records))
    else:
        project_id = str(body.entity_id or "").strip()
        await cur.execute(
            """select distinct source_key,record_key
            from business_flow_projection_leaf_rows
            where org_id='local' and recognized_project_id=%s
            order by source_key,record_key""",
            (project_id,),
        )
        records.update(_source_record_pairs(await cur.fetchall()))
        # Project number is a display/master-data structure field only.  The
        # impact scope must follow the same name-only business identity as the
        # recognition and mutation paths; otherwise a number-looking source
        # value can make an unrelated project's rows participate in rebuilds.
        project_name = str(authoritative.get("project_name") or "").strip().casefold()
        tokens = [project_name] if project_name else []
        if tokens:
            await cur.execute(
                """select distinct source.source_key,source.record_key
                from source_transactions source
                cross join lateral unnest(array[
                  coalesce(source.desc_project,''),
                  coalesce(source.desc_project_addr,''),
                  coalesce(source.sw_project_addr,''),
                  coalesce(source.raw_json->>'source_project_token',''),
                  coalesce(source.raw_json->>'source_project_text','')
                ]) candidate(value)
                cross join lateral regexp_split_to_table(candidate.value, '\\|') token(value)
                where source.org_id='local' and coalesce(source.is_deleted,0)=0
                  and lower(trim(token.value))=any(%s::text[])
                order by source.source_key,source.record_key""",
                (tokens,),
            )
            records.update(_source_record_pairs(await cur.fetchall()))

        if project_name:
            from .source_import_changes import address_evidence_peers

            records.update(await address_evidence_peers(cur, [project_name], directory_change=True))
    ordered_records = sorted(records)
    if ordered_records:
        source_keys = [item[0] for item in ordered_records]
        record_keys = [item[1] for item in ordered_records]
        await cur.execute(
            """with scoped(source_key,record_key) as (
              select * from unnest(%s::text[], %s::text[])
            )
            select distinct leaf.source_key,leaf.record_key,
              leaf.recognized_project_id as project_id
            from business_flow_projection_leaf_rows leaf
            join scoped on scoped.source_key=leaf.source_key
             and scoped.record_key=leaf.record_key
            where leaf.org_id='local'
            order by leaf.source_key,leaf.record_key,leaf.recognized_project_id""",
            (source_keys, record_keys),
        )
        project_ids.extend(
            str(row.get("project_id") or "").strip()
            for row in await cur.fetchall()
            if str(row.get("project_id") or "").strip()
        )
    return _ordered_unique(project_ids), {
        "source_records": [
            {"source_key": source_key, "record_key": record_key}
            for source_key, record_key in ordered_records
        ]
    }


def _source_record_pairs(rows) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for raw in rows:
        row = dict(raw)
        pair = (
            str(row.get("source_key") or "").strip(),
            str(row.get("record_key") or "").strip(),
        )
        if all(pair):
            pairs.add(pair)
    return pairs


def _ordered_unique(values) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in values:
        value = str(raw or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _authoritative_row_revision(authoritative: Mapping[str, object]) -> int:
    """Return the persisted row revision used to seed a legacy OCC guard."""

    candidate = authoritative.get("authoritative_revision")
    if candidate in (None, ""):
        candidate = authoritative.get("revision")
    mapping = authoritative.get("mapping")
    if candidate in (None, "") and isinstance(mapping, Mapping):
        candidate = mapping.get("revision")
    if candidate in (None, ""):
        return 0
    return max(0, int(candidate))


def _source_import_job_request_scope(
    job_type: str,
    request_scope: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Keep global vendor coverage repairable across concurrent source scopes."""
    if (str(job_type or "").strip() == "rebuild_vendor_resolution"
            and (request_scope or {}).get("scope_version") != 2):
        return {"source_records": []}
    from .deferred_project_publication import publication_request_scope

    return publication_request_scope(job_type, request_scope)


class PostgresBusinessRepository:
    def __init__(self, dsn: str, *, connection_pool: AsyncPostgresPool | None = None) -> None:
        self._dsn = dsn
        self._pool = connection_pool or AsyncPostgresPool(dsn)

    async def capture_flow_content_read(self, **kwargs):
        from .flow_content_publication import capture_flow_content_read

        return await capture_flow_content_read(self._pool, **kwargs)

    async def register_flow_content_read(self, read, **kwargs):
        from .flow_content_publication import register_flow_content_read

        return await register_flow_content_read(self._pool, read, **kwargs)

    async def load_flow_content_manifest(self, **kwargs):
        from .flow_content_publication import load_flow_content_manifest

        return await load_flow_content_manifest(self._pool, **kwargs)

    async def read_financial_ledger_candidates(self, payload: dict, *, user: UserContext) -> dict:
        from .financial_ledger_candidates import load_candidates

        return await load_candidates(self, payload, user)

    async def preview_financial_ledger(self, payload: dict, *, user: UserContext) -> dict:
        from .financial_ledger_accounting import prepare_repository_accounting

        public, _, _, _ = await prepare_repository_accounting(self, payload, user)
        return public

    async def read_published_financial_ledger(self, project_id: str, *, user: UserContext) -> dict:
        from .financial_ledger_accounting import _hash, _json, read_ledger
        from .postgres_mutations import _require_project

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set transaction isolation level repeatable read read only")
                await _require_project(cur, project_id, user, lock=False)
                ledger = await read_ledger(cur, project_id, org_id=user.org_id)
                from .ledger_decision_accounting import readable_decision_context

                context = await readable_decision_context(cur, ledger.get("import_context") or {}, user)
        value = json.loads(_json({"schema": "published_ledger.v1", "org_id": user.org_id, "project_id": project_id,
            "revision": int(ledger.get("revision") or 0), "version_id": ledger.get("version_id"),
            "lines": ledger.get("ledger_lines") or [], "import_context": context}))
        return {**value, "content_hash": _hash(value)}

    async def edit_history(self, *, user: UserContext) -> dict:
        from .edit_history import load_history

        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                return (await load_history(cur, user)).public()

    async def move_edit_history(self, request, *, user, operation_id, diagnostics_id) -> dict:
        from .edit_history_mutations import move_history
        from .event_delivery import delivered_mutation_result

        result = await move_history(self, request, user=user, operation_id=operation_id,
                                    diagnostics_id=diagnostics_id)
        return await delivered_mutation_result(self._pool, result)

    async def commit_mutation(
        self, body: MutationDryRunRequest, *, user: UserContext, impact: ImpactRule,
        operation_id: str, diagnostics_id: str,
    ) -> MutationCommitResponse:
        from .edit_history import load_history
        from .edit_history_effects import targets_for
        from .event_delivery import delivered_mutation_result

        _validate_typed_mutation_revision_contract(body)
        _expected_revisions(body, primary_entity_key=_entity_key(body, user_id=user.user_id))
        prepared_accounting = None
        if body.entity_type == "financial_ledger":
            from .financial_ledger_accounting import prepare_repository_accounting

            # A retry returns the original atomic result even if inputs changed
            # after that successful commit. The final transaction checks again.
            replay_result = None
            async with self._pool.connection() as replay_conn:
                async with replay_conn.cursor() as replay_cur:
                    previous = await self._mutation_by_idempotency_key(
                        replay_cur, str(body.idempotency_key or body.client_mutation_id or ""))
                    if previous is not None:
                        _assert_idempotent_replay_matches(previous, body, user=user)
                        replay_result = await self._mutation_response_from_row(replay_cur, previous)
            if replay_result is not None:
                # Resolve the original commit's retained scope receipts after
                # releasing the read connection, just like the first response.
                return await delivered_mutation_result(self._pool, replay_result)
            prepared_accounting = await prepare_repository_accounting(self, body.payload, user)
            if any(change["kind"] == "leaf" for change in prepared_accounting[0]["changes"]):
                impact = impact.model_copy(update={
                    "direct_tables": [*impact.direct_tables, "split_rows"],
                    "compute_jobs": ["rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_supplier_rollups", *impact.compute_jobs]})
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                history = await load_history(cur, user, lock=True) if targets_for(body) else None
                if prepared_accounting is not None and body.payload.get("decision_protocol"):
                    prepared_accounting[1]["leaf_history"] = await load_history(cur, user, lock=True)
                result = await self._commit_mutation_in_transaction(
                    cur, body, user=user, impact=impact, operation_id=operation_id,
                    diagnostics_id=diagnostics_id, history=history,
                    prepared_accounting=prepared_accounting,
                )
        return await delivered_mutation_result(self._pool, result)

    async def commit_mutation_batch(self, body, *, user, operation_id, diagnostics_id):
        from .event_delivery import delivered_mutation_result
        from .mutation_batches import commit_batch

        result = await commit_batch(self, body, user=user, operation_id=operation_id, diagnostics_id=diagnostics_id)
        return await delivered_mutation_result(self._pool, result)

    async def mutation_receipt(self, request, *, user):
        from .mutation_receipts import read_mutation_receipt

        return await read_mutation_receipt(self, request, user=user)

    async def _commit_mutation_in_transaction(
        self,
        cur,
        body: MutationDryRunRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
        history=None,
        restore=None,
        history_actions=None,
        prepared_accounting=None,
    ) -> MutationCommitResponse:
        if impact.operation == "*":
            raise UnknownImpact
        _validate_typed_mutation_revision_contract(body)
        entity_key = _entity_key(body, user_id=user.user_id)
        # Reject every unimplemented operation/entity pair before revisions, audit, or jobs.
        # The registry performs the same check again inside the transaction.
        from .postgres_mutations import MUTATION_HANDLERS

        if (body.operation, body.entity_type) not in MUTATION_HANDLERS:
            raise MutationRejected(
                400, "unregistered_typed_mutation", "mutation is not implemented for PostgreSQL"
            )
        expected_revisions = dict(_expected_revisions(body, primary_entity_key=entity_key))
        guard_revisions = {
            key: value for key, value in expected_revisions.items() if key != entity_key
        }
        from psycopg.types.json import Jsonb

        idempotency_key = str(
            body.idempotency_key or body.client_mutation_id or ""
        ).strip()
        await self._lock_mutation_idempotency_key(cur, idempotency_key)
        existing = await self._mutation_by_idempotency_key(
            cur,
            idempotency_key,
        )
        if existing is not None:
            _assert_idempotent_replay_matches(existing, body, user=user)
            return await self._mutation_response_from_row(cur, existing)
        from .financial_edit import prepare_scalar_edit, scalar_edit_enabled

        scalar_edit = None
        if restore is None and history_actions is None and scalar_edit_enabled(body):
            scalar_edit = await prepare_scalar_edit(cur, body, user, operation_id=operation_id)
        from .financial_ledger_accounting import lock_accounting_mutation_scope

        if prepared_accounting is not None:
            from psycopg.errors import LockNotAvailable

            from .dependency_scopes import lock_mutation_scope

            await cur.execute("set local lock_timeout='2s'")
            try:
                await lock_mutation_scope(cur, (body,), user,
                                         expected_versions=prepared_accounting[1]["dependency_guard"].versions)
            except LockNotAvailable as exc:
                raise MutationRejected(503, "ledger_accounting_busy",
                                       "Accounting inputs are updating; retry with the same idempotency key") from exc
        # History already locks and authorizes both recorded project scopes.
        # Its inverse may restore automatic/unmatched text, which is not a new
        # selection from today's project master. Lock the original typed edit;
        # restore_effects still validates OCC and restores the guarded inputs.
        if restore is not None:
            from .financial_ledger_accounting import lock_accounting_mutation_scopes

            # Only the internal history mover supplies this scope, after its
            # action permission check. The normal lock helper rechecks access.
            # Keep both restored owners even when the original command names
            # the project the row is currently leaving during undo.
            await lock_accounting_mutation_scopes(cur, (restore["original"],), user,
                extra_project_ids=restore.get("authorized_project_ids", ()))
        else:
            await lock_accounting_mutation_scope(cur, body, user)
        contract_projects = set()
        if body.entity_type in {"contract_ledger", "contract_ledger_line"}:
            from .contract_edit_history import contract_project_scope

            contract_projects = await contract_project_scope(cur, body, user)
        initial_primary_revision = 0
        if str(body.revision_scope or "row").strip() == "row":
            initial_primary_revision = _authoritative_row_revision(
                await read_authoritative_mutation(cur, body, user=user)
            )
        for revision_key in sorted(expected_revisions):
            initial_revision = (
                initial_primary_revision if revision_key == entity_key else 0
            )
            await cur.execute(
                """
                insert into business_revisions(entity_key, revision)
                values (%s, %s)
                on conflict(entity_key) do nothing
                """,
                (revision_key, initial_revision),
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
                await cur.execute(
                    """select current_value,modified_by,modified_at
                    from business_revisions where entity_key=%s""",
                    (revision_key,),
                )
                conflict_row = await cur.fetchone() or {}
                raise RevisionConflict(
                    current_revision,
                    entity_key=revision_key,
                    expected_revision=expected_revision,
                    current_value=conflict_row.get("current_value"),
                    current_actor=str(conflict_row.get("modified_by") or ""),
                    current_modified_at=str(conflict_row.get("modified_at") or ""),
                )
            current_revisions[revision_key] = current_revision
        next_revision = current_revisions.get(entity_key, 0) + 1
        audit_id = uuid.uuid4().hex
        from .edit_history_effects import apply_inverse, read_effects
        from .split_edit_inputs import prepare_split_input

        if restore is None:
            materialized_ids = await prepare_split_input(cur, body, user)
            if materialized_ids and history is not None:
                from .contract_edit_history import rebase_assignment_split_guard

                # First deletion retains automatic inputs before capturing its
                # inverse. This copy is not an intervening edit of assignments.
                assigned_ids = {effect["target"]["keys"]["row_id"] for action in (*history.actions, *(history_actions or ()))
                                for effect in action["effects"]
                                if effect["target"]["table"] == "cloud_contract_row_overrides"
                                and not effect["target"].get("split_assignment_guard")}
                for row_id in sorted(assigned_ids.intersection(materialized_ids)):
                    await rebase_assignment_split_guard(cur, history, row_id=row_id, previous_revision=0,
                                                        desired={"is_deleted": 0}, user=user, extra_actions=history_actions or ())
        profile_participated = None
        if (body.entity_type == "project_profile" and body.operation == "upsert"
                and body.payload.get("field_key") in {"cost_owner", "show_in_cost_summary"}):
            from .project_grouping import project_profile_participates

            old_profile = await read_authoritative_mutation(cur, body, user=user)
            profile_participated = project_profile_participates(old_profile)
        before_effects = await read_effects(cur, body, user, lock=True, before_forward=True) if history is not None else []
        if restore is None:
            if prepared_accounting is not None:
                from .financial_ledger_accounting import apply_financial_ledger_mutation

                await apply_financial_ledger_mutation(cur, body, user, prepared=prepared_accounting)
            else:
                await apply_typed_mutation(cur, body, user)
        else:
            await apply_inverse(cur, restore.get("original", body), user, restore["effects"], side=restore["side"])
        from .dependency_scopes import DependencyScope
        from .recovery_inputs import advance_input_revision

        # Only the submitted command advances recovery identity. The held fence
        # includes authoritative writes before permission-filtered invalidation;
        # nested ledger writes and later projection work must not stamp again.
        held_scope = getattr(cur.connection, "_costflow_dependency_scope", None)
        if (not held_scope or not held_scope[2]
                or not isinstance(held_scope[1], DependencyScope)
                or held_scope[1].org_id != user.org_id):
            raise RuntimeError("Committed input requires its authoritative dependency fence")
        await advance_input_revision(cur, held_scope[1])
        for revision_key in sorted(current_revisions):
            await cur.execute(
                """
                update business_revisions
                set revision = %s, updated_at = now()
                where entity_key = %s
                """,
                (current_revisions[revision_key] + 1, revision_key),
            )
        authoritative = _normalize_authoritative_snapshot(
            await read_authoritative_mutation(cur, body, user=user)
        )
        same_participation = (profile_participated is not None and
                              profile_participated == project_profile_participates(authoritative))
        if same_participation:
            from .impact import ImpactGraph

            impact = ImpactGraph().resolve(body.operation, body.entity_type)
        if "rebuild_project_resolution" in impact.compute_jobs:
            from .flow_contract_scope import with_project_contract_refresh

            impact = await with_project_contract_refresh(cur, impact)
        if scalar_edit is not None:
            from .financial_edit import publish_scalar_edit, scalar_committed_delta

            await cur.execute("select revision from split_rows where org_id=%s and row_id=%s",
                              (user.org_id, body.entity_id))
            manual = await cur.fetchone()
            publication = await publish_scalar_edit(cur, scalar_edit, expected_manual_revision=manual["revision"])
            authoritative["committed_delta"] = _normalize_authoritative_snapshot(
                scalar_committed_delta(scalar_edit, publication, client_mutation_id=body.client_mutation_id))
            authoritative["financial_commit"] = _normalize_authoritative_snapshot({
                "operation_id": operation_id, "flow_revision": publication["flow_revision"],
                "financial_revision": publication["financial_revision"],
                "changed_project_ids": list(publication["changed_project_ids"])})
        held_scope = getattr(cur.connection, "_costflow_dependency_scope", None)
        if held_scope:
            from .permissions import ADMIN_ROLES

            scope = held_scope[1]
            projects = list(scope.project_ids)
            if str(user.role or "").strip() not in ADMIN_ROLES:
                projects = [project for project in projects if project in user.project_ids]
            authoritative["invalidation"] = {"global": scope.global_write, "project_ids": projects}
        content_hash = _authoritative_content_hash(authoritative)
        if history is not None:
            from .edit_history import EditHistory, publish_history_revision, save_history
            from .edit_history_effects import describe_edit, effects_between

            after_effects = await read_effects(cur, body, user)
            effects = effects_between(before_effects, after_effects)
            if effects:
                from .budget_edit_history import budget_history_command

                description, history_projects = await describe_edit(cur, body, before_effects, after_effects, user, effects=effects)
                action = {
                    "action_id": audit_id, "description": description, "project_ids": history_projects,
                    "created_at": datetime.now(UTC).isoformat(), "edit_count": 1,
                    "commands": [budget_history_command(body, effects)],
                    "effects": [{**effect, "command_index": 0} for effect in effects],
                }
                if history_actions is None:
                    history.append(action)
                else:
                    history_actions.append(action)
            else:
                for previous, current in zip(before_effects, after_effects, strict=True):
                    history.rebase_guard(target=current["target"], previous_revision=previous["revision"],
                                         revision=current["revision"], state=current["state"],
                                         row_state=current["row_state"],
                                         related=None if body.entity_type in {
                                             "off_process_cost", "off_process_payment", "custom_column", "custom_cell_value", "project_budget_version", "split_row", "contract_row_override"}
                                         else current["related"])
                    if history_actions:
                        EditHistory(cursor=len(history_actions), actions=history_actions).rebase_guard(
                            target=current["target"], previous_revision=previous["revision"],
                            revision=current["revision"], state=current["state"],
                            row_state=current["row_state"],
                            related=None if body.entity_type in {
                                "off_process_cost", "off_process_payment", "custom_column", "custom_cell_value", "project_budget_version"}
                            else current["related"],
                        )
                if body.entity_type in {"off_process_cost", "off_process_payment"}:
                    from .off_process_edit_history import rebase_off_process_relations

                    boundaries = [{"target": row["target"], "before": row["state"], "before_revision": row["revision"]}
                                  for row in before_effects]
                    await rebase_off_process_relations(cur, history, body, boundaries, after_effects, side="before", user=user)
                    if history_actions:
                        await rebase_off_process_relations(cur, EditHistory(cursor=len(history_actions), actions=history_actions),
                            body, boundaries, after_effects, side="before", user=user)
                if body.entity_type in {"custom_column", "custom_cell_value"}:
                    from .custom_column_history import rebase_column_relations

                    boundaries = [{"target": row["target"], "before": row["state"], "before_revision": row["revision"]}
                                  for row in before_effects]
                    rebase_column_relations(history, body, boundaries, after_effects, side="before")
                    if history_actions:
                        rebase_column_relations(EditHistory(cursor=len(history_actions), actions=history_actions),
                            body, boundaries, after_effects, side="before")
                if body.entity_type == "project_budget_version":
                    from .budget_edit_history import rebase_budget_relations
                    from .budget_selection_history import rebase_selection_versions

                    boundaries = [{"target": row["target"], "before": row["state"], "before_revision": row["revision"],
                                   "before_versions": row["related"]}
                                  for row in before_effects]
                    rebase_budget_relations(history, body, boundaries, after_effects, side="before")
                    await rebase_selection_versions(cur, history, body, boundaries, after_effects, side="before", user=user)
                    if history_actions:
                        rebase_budget_relations(EditHistory(cursor=len(history_actions), actions=history_actions),
                            body, boundaries, after_effects, side="before")
                        await rebase_selection_versions(cur, EditHistory(cursor=len(history_actions), actions=history_actions),
                            body, boundaries, after_effects, side="before", user=user)
            if history_actions is None:
                await save_history(cur, user, history)
            if effects and history_actions is None:
                await publish_history_revision(cur, user, history, operation_id=operation_id,
                                               diagnostics_id=diagnostics_id)
        revision_scope = str(body.revision_scope or "row")
        field_key = str(body.field_key or body.payload.get("field_key") or "").strip()
        current_value = body.payload.get("new_value", authoritative)
        if restore is not None:
            value_index = 1 if body.entity_type == "vendor_resolution_override" else 0
            effect = restore["effects"][value_index]
            restored_state = effect[restore["side"]]
            current_value = (restored_state.get(effect["target"]["value_field"])
                             if restored_state and not restored_state.get("is_deleted") else None)
            if body.entity_type == "split_row" and restored_state and "leaf_overrides_json" in effect["target"]["fields"]:
                current_value = json.loads(restored_state.get("leaf_overrides_json") or "{}").get(
                    effect["target"]["value_field"])
        await cur.execute(
            """update business_revisions
            set revision_scope=%s,entity_type=%s,entity_id=%s,field_key=%s,
                current_value=%s,modified_by=%s,modified_at=now(),content_hash=%s
            where entity_key=%s""",
            (
                revision_scope,
                body.entity_type,
                str(body.entity_id or ""),
                field_key,
                Jsonb(current_value),
                str(user.display_name or user.user_id),
                content_hash,
                entity_key,
            ),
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
                impact,
                authoritative_result,
                expected_revision,
                revision_scope,
                field_key
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                Jsonb(authoritative),
                _expected_revision_value(body),
                revision_scope,
                field_key,
            ),
        )
        if body.entity_type in {"contract_ledger", "contract_ledger_line"}:
            contract_projects.update(await contract_project_scope(cur, body, user))
        if same_participation:
            project_ids, request_scope = list(_job_project_ids(body)), {}
        else:
            project_ids, request_scope = await _derive_mutation_job_scope(cur, body=body, authoritative=authoritative)
        held_scope = getattr(cur.connection, "_costflow_dependency_scope", None)
        if held_scope and held_scope[1].write_project_ids is not None:
            exact = held_scope[1]
            if body.entity_type == "split_row" and "source_records" in request_scope:
                request_scope["source_records"] = [dict(source_key=s, record_key=k) for s, k in
                    sorted(set(exact.source_records) | _source_record_pairs(request_scope["source_records"]))]
            project_ids = list(exact.write_project_ids)
            request_scope.update(scope_version=2, scope_kind="records", global_reason=None,
                                 write_project_ids=project_ids,
                                 comparison_project_ids=list(exact.comparison_project_ids or ()))
        from .dependency_scopes import mutation_changes_candidates

        request_scope["candidate_change"] = not same_participation and mutation_changes_candidates(body)
        request_scope["mutation_entity_type"] = body.entity_type
        from .impact import mutation_changes_financial_values

        request_scope["financial_change"] = not same_participation and mutation_changes_financial_values(body)
        request_scope["requires_supplier_rollup"] = "recalculate_supplier_rollups" in impact.compute_jobs
        publication_projects = contract_projects | (set(project_ids) if body.entity_type == "split_row" else set())
        if scalar_edit is not None:
            publication_projects = set(authoritative["committed_delta"]["projects"])
        event_sequence = 0
        for publication_scope in sorted(publication_projects) or [None]:
            event_sequence = await _append_change_event(
                cur, body=body, user=user, audit_id=audit_id, operation_id=operation_id,
                diagnostics_id=diagnostics_id, revision=next_revision, authoritative=authoritative,
                content_hash=content_hash, scope_key=publication_scope,
            )
        queued_jobs: list[QueuedJob] = []
        if contract_projects:
            project_ids = sorted(set(project_ids) | contract_projects)
        source_key, source_batch_id = _job_source_scope(body)
        compute_jobs = impact.compute_jobs
        if scalar_edit is not None:
            compute_jobs = []  # Required FLOW/financial authority already committed with this mutation.
        elif body.entity_type == "split_row" and (not request_scope["financial_change"]
                or not project_ids and request_scope.get("scope_kind") == "records"):
            # This legacy consumer interprets [] as all projects. An explicit
            # empty leaf ownership scope has no contract attribution to rebuild;
            # notes also retain their existing non-financial path.
            compute_jobs = [kind for kind in compute_jobs if kind != "recalculate_contract_rollups"]
        if body.entity_type == "financial_ledger" and not authoritative.get("financial_changed"):
            from .ledger_projection import comparison_published_or_pending

            comparison = authoritative.get("import_context") or {}
            ready = not comparison.get("comparison_changed") and await comparison_published_or_pending(
                cur, org_id=user.org_id, project_id=body.entity_id, content_hash=comparison.get("comparison_hash"))
            compute_jobs = [] if ready else ["recalculate_project_rollups"]
        for job_type in compute_jobs:
            from .deferred_project_publication import publication_request_scope
            from .dependency_scopes import projection_global_write

            job_request_scope = publication_request_scope(job_type, {**request_scope, "dependency_global": projection_global_write({
                "job_type": job_type, "project_ids": project_ids, "source_batch_id": source_batch_id,
                "request_scope": request_scope})})
            job = QueuedJob(
                job_id=uuid.uuid4().hex,
                job_type=job_type,
                cache_scopes=list(impact.cache_scopes),
                project_ids=project_ids,
                source_key=source_key,
                source_batch_id=source_batch_id,
                request_scope=job_request_scope,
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
                    request_scope,
                    source_detail,
                    rows_imported,
                    rows_skipped,
                    status
                )
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    Jsonb(job.request_scope),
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
            authoritative=authoritative,
            entity_key=entity_key,
            revision_scope=revision_scope,
            field_key=field_key,
            event_sequence=event_sequence,
            content_hash=content_hash,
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

    async def _lock_mutation_idempotency_key(self, cur, idempotency_key: str) -> None:
        clean_key = str(idempotency_key or "").strip()
        if not clean_key:
            return
        await cur.execute(
            "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (clean_key,),
        )

    async def list_recoverable_mutations(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> RecoverableMutationListResponse:
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    with latest as (
                        select distinct on (mutation.entity_key)
                               mutation.audit_id,
                               mutation.operation_id,
                               mutation.diagnostics_id,
                               mutation.user_id,
                               mutation.entity_key,
                               mutation.operation,
                               mutation.entity_type,
                               mutation.entity_id,
                               mutation.payload,
                               mutation.created_at
                        from business_mutations mutation
                        order by mutation.entity_key,
                                 mutation.created_at desc,
                                 mutation.audit_id desc
                    )
                    select latest.*, revision.revision as expected_revision
                    from latest
                    join business_revisions revision
                      on revision.entity_key = latest.entity_key
                    where latest.operation = 'delete'
                      and latest.entity_type <> ''
                      and latest.entity_id <> ''
                    order by latest.created_at desc, latest.audit_id desc
                    limit %s offset %s
                    """,
                    (int(limit) + 1, int(offset)),
                )
                rows = list(await cur.fetchall())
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
                    payload=dict(row.get("payload") or {}),
                    created_at=str(row.get("created_at") or ""),
                )
                for row in rows[:limit]
            ],
            limit=limit,
            offset=offset,
            has_more=len(rows) > limit,
        )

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
                request_scope,
                created_at
            from business_compute_jobs
            where audit_id = %s
            order by created_at, job_id
            """,
            (audit_id,),
        )
        job_rows = await cur.fetchall()
        job_order = {kind: index for index, kind in enumerate(dict(row["impact"] or {}).get("compute_jobs", []))}
        job_rows.sort(key=lambda job: (job_order.get(job["job_type"], len(job_order)), str(job["job_id"])))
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
                    request_scope=dict(job.get("request_scope") or {}),
                )
                for job in job_rows
            ],
            authoritative=dict(row["authoritative_result"] or {}),
            entity_key=str(row.get("entity_key") or ""),
            revision_scope=str(row.get("revision_scope") or "row"),
            field_key=str(row.get("field_key") or ""),
            event_sequence=await _event_sequence_for_audit(cur, audit_id),
            content_hash=_authoritative_content_hash(
                dict(row.get("authoritative_result") or {})
            ),
        )

    async def _source_import_response_from_row(self, cur, row) -> SourceImportResponse:
        audit_id = str(row["audit_id"] or "")
        payload_raw = row["payload"] or {}
        payload = (
            dict(payload_raw)
            if isinstance(payload_raw, dict)
            else json.loads(str(payload_raw or "{}"))
        )
        stored_response = _source_import_response_from_payload(payload)
        if stored_response is not None:
            return stored_response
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
        ramp_reconciliation = dict(
            payload.get("ramp_reconciliation") or {}
        )
        authoritative_readback = dict(
            ramp_reconciliation.get("authoritative_readback") or {}
        )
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
                request_scope,
                source_detail,
                rows_imported,
                rows_skipped,
                status,
                created_at
            from business_compute_jobs
            where audit_id = %s
            order by array_position(%s::text[], job_type), created_at, job_id
            """,
            (audit_id, list(impact.compute_jobs)),
        )
        job_rows = await cur.fetchall()
        rows_imported = max(0, int(payload.get("rows_imported") or 0))
        rows_skipped = max(0, int(payload.get("rows_skipped") or 0))
        if job_rows:
            rows_imported = max(int(job["rows_imported"] or 0) for job in job_rows)
            rows_skipped = max(int(job["rows_skipped"] or 0) for job in job_rows)
        await cur.execute(
            """
            select source_key, updated_at, status, detail, excel_path
            from business_source_metadata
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
                    request_scope=dict(job.get("request_scope") or {}),
                )
                for job in job_rows
            ],
            business_changed=bool(payload.get("business_changed", True)),
            receipt_status=str(
                payload.get("receipt_status") or RAMP_RECEIPT_APPLIED
            ),
            ramp_reconciliation=ramp_reconciliation,
            authoritative_readback=authoritative_readback,
        )

    async def record_client_diagnostic(
        self,
        body: ClientDiagnosticRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ClientDiagnosticResponse:
        from psycopg.types.json import Jsonb

        conn = await self._pool.acquire()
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
        conn = await self._pool.acquire()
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

    async def _import_ramp_source(
        self,
        body: SourceImportRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
    ) -> SourceImportResponse:
        from psycopg.types.json import Jsonb

        source_kind = "source_rows"
        entity_key = f"{source_kind}:{SOURCE_RAMP}"
        idempotency_key = str(
            body.idempotency_key or body.client_import_id or ""
        ).strip()
        request_payload = _source_import_request_payload(body)
        current_ts = datetime.now(UTC).timestamp()
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await self._lock_mutation_idempotency_key(cur, idempotency_key)
                existing_mutation = await self._mutation_by_idempotency_key(
                    cur, idempotency_key
                )
                if existing_mutation is not None:
                    _assert_idempotent_request_matches(
                        existing_mutation,
                        user_id=user.user_id,
                        operation="import",
                        entity_type=source_kind,
                        entity_id=SOURCE_RAMP,
                        payload=request_payload,
                        stored_payload=_stored_source_import_request_payload(
                            existing_mutation.get("payload")
                        ),
                    )
                    return await self._source_import_response_from_row(
                        cur, existing_mutation
                    )
                from .dependency_scopes import (
                    DependencyScope,
                    lock_global_scope,
                    lock_source_import_inputs,
                )
                from .recovery_inputs import advance_input_revision

                await lock_source_import_inputs(cur, org_id=user.org_id)
                await cur.execute(
                    """insert into business_revisions(entity_key,revision)
                    values(%s,0) on conflict(entity_key) do nothing""",
                    (entity_key,),
                )
                await cur.execute(
                    """select revision from business_revisions
                    where entity_key=%s for update""",
                    (entity_key,),
                )
                revision_row = await cur.fetchone()
                current_revision = (
                    int(revision_row["revision"]) if revision_row else 0
                )
                if int(body.base_revision) != current_revision:
                    raise RevisionConflict(
                        current_revision,
                        entity_key=entity_key,
                        expected_revision=int(body.base_revision),
                    )

                existing_rows = await _load_ramp_repository_rows(
                    cur,
                    lock_manual_rows=True,
                )
                incoming_rows = [dict(row) for row in body.rows]
                preview_plan = _ramp_repository_plan(
                    existing_rows=existing_rows,
                    incoming_rows=incoming_rows,
                    form_key=str(body.form_key or ""),
                    resolutions=[
                        dict(item)
                        for item in list(
                            getattr(body, "ramp_resolutions", ()) or ()
                        )
                    ],
                )
                preview_plan = verify_ramp_reconciliation_plan(
                    expected_plan_hash=str(
                        body.reconciliation_plan_hash or ""
                    ),
                    plan=preview_plan,
                    source_revision=current_revision,
                )
                plan = preview_plan
                plan["preview_reconciliation_plan_hash"] = str(
                    preview_plan["reconciliation_plan_hash"]
                )
                if not bool(plan.get("confirm_allowed")):
                    raise RampReconciliationError(
                        "ramp_reconciliation_ambiguous:"
                        + json.dumps(
                            list(plan.get("ambiguous_matches") or []),
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        )
                    )

                existing_by_key = {
                    str(row.get("record_key") or ""): row
                    for row in existing_rows
                    if str(row.get("record_key") or "")
                }
                actions = [
                    dict(action) for action in list(plan.get("actions") or [])
                ]
                for action in actions:
                    if not bool(action.get("manual_rebase_required")):
                        continue
                    record_key = str(action.get("record_key") or "")
                    old = existing_by_key[record_key]
                    if not list(old.get("manual_rows") or []):
                        action["manual_rebase_required"] = False
                        continue
                    incoming = incoming_rows[int(action["input_index"])]
                    recomputed_rebase = scale_manual_leaf_amounts(
                        old_amount=old.get("amount"),
                        new_amount=incoming.get("amount"),
                        leaves=_ramp_manual_leaves(old),
                    )
                    if recomputed_rebase != dict(
                        action.get("manual_rebase_plan") or {}
                    ):
                        raise RampReconciliationError(
                            "ramp_reconciliation_stale_preview"
                        )
                plan["actions"] = actions

                business_changed = bool(plan.get("business_changed"))
                from .source_import_changes import (
                    incoming_project_candidates,
                    supports_resolved_source_scope,
                )

                changed_actions = [action for action in actions if action.get("kind") != "exact_existing"]
                scoped_keys = sorted({str(action.get(key) or "") for action in changed_actions
                                      for key in ("record_key", "legacy_record_key")} - {""})
                source_scope_v2 = business_changed and await supports_resolved_source_scope(
                    cur, org_id=user.org_id, source_key=SOURCE_RAMP, record_keys=scoped_keys)
                comparison_projects = []
                from .flow_contract_scope import has_projected_contracts

                membership = []
                record_scope = tuple((SOURCE_RAMP, key) for key in scoped_keys)
                recognition_peers = set()
                if business_changed:
                    changed_inputs = [dict(incoming_rows[int(action["input_index"])],
                                           record_key=str(action["record_key"]))
                                      for action in changed_actions if action.get("input_index") is not None]
                    incoming_groups = set()
                    incoming_projects = await incoming_project_candidates(
                        cur, source_key=SOURCE_RAMP, rows=changed_inputs, allocation_groups=incoming_groups,
                        recognition_peers=recognition_peers, removed_keys=set(scoped_keys) -
                        {row["record_key"] for row in changed_inputs}, peers_only=not source_scope_v2)
                    record_scope = tuple(sorted(set(record_scope) | recognition_peers))
                if source_scope_v2:
                    from .dependency_scopes import _expand_scope

                    needs_contract_attribution = bool(incoming_groups) or await has_projected_contracts(cur, record_scope)
                    if needs_contract_attribution:
                        from .flow_contract_scope import expand_payment_scope
                        membership = [(SOURCE_RAMP, *item) for item in sorted(incoming_groups)]
                        record_scope = await expand_payment_scope(cur, record_scope, membership)
                    scope = await _expand_scope(cur, org_id=user.org_id,
                        records=record_scope,
                        projects=incoming_projects, ramp=True, expand_ledgers=True)
                    comparison_projects = list(scope.project_ids)
                elif business_changed:
                    await lock_global_scope(cur, org_id=user.org_id)
                receipt_status = (
                    RAMP_RECEIPT_APPLIED
                    if business_changed
                    else RAMP_RECEIPT_AUDIT_ONLY
                )
                next_revision = current_revision + (
                    1 if business_changed else 0
                )
                source_batch_id = uuid.uuid4().hex
                audit_id = uuid.uuid4().hex
                rows_imported = sum(
                    1
                    for action in actions
                    if str(action.get("kind") or "")
                    in {
                        "new",
                        "migrate_legacy",
                        "amount_only_change",
                        "content_change",
                        "reactivate",
                    }
                )
                receipt = _ramp_plan_receipt(plan)
                receipt.update(
                    {
                        "receipt_version": "ramp.import-receipt.v2",
                        "receipt_status": receipt_status,
                        "source_key": SOURCE_RAMP,
                        "source_batch_id": source_batch_id,
                        "file_sha256": _ramp_file_sha256(body),
                        "base_revision": current_revision,
                        "result_revision": next_revision,
                        "operation_id": operation_id,
                        "diagnostics_id": diagnostics_id,
                    }
                )
                payload = dict(request_payload)
                payload.update(
                    {
                        "source_batch_id": source_batch_id,
                        "rows_imported": rows_imported,
                        "business_changed": business_changed,
                        "receipt_status": receipt_status,
                        "ramp_reconciliation": receipt,
                    }
                )
                if business_changed:
                    await cur.execute(
                        """update business_revisions set revision=%s,
                        updated_at=now() where entity_key=%s""",
                        (next_revision, entity_key),
                    )
                await cur.execute(
                    """
                    insert into business_mutations(
                      audit_id,operation_id,diagnostics_id,user_id,entity_key,
                      client_mutation_id,actor_session_id,idempotency_key,
                      operation,entity_type,entity_id,base_revision,revision,
                      payload,impact,expected_revision,revision_scope,field_key
                    ) values (
                      %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                    )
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
                        SOURCE_RAMP,
                        int(body.base_revision),
                        next_revision,
                        Jsonb(payload),
                        Jsonb(impact.model_dump()),
                        int(body.base_revision),
                        "collection",
                        "",
                    ),
                )

                if source_scope_v2:
                    from .source_flow_preparation import prepare_source_flow_images

                    await prepare_source_flow_images(cur, user=user, operation_id=operation_id, audit_id=audit_id,
                        source_records=tuple((SOURCE_RAMP, key) for key in scoped_keys),
                        project_ids=tuple(comparison_projects))
                affected_record_keys: list[str] = []
                retired_record_keys: list[str] = []
                raw_audit_record_keys: list[str] = []
                manual_rebases: list[dict[str, object]] = []
                for action in actions:
                    kind = str(action.get("kind") or "")
                    if kind == "exact_existing":
                        if bool(action.get("raw_audit_changed")):
                            record_key = str(
                                action.get("record_key") or ""
                            )
                            await _update_ramp_raw_audit(
                                cur,
                                import_row=incoming_rows[
                                    int(action["input_index"])
                                ],
                                record_key=record_key,
                                occurrence_ordinal=int(
                                    action["occurrence_ordinal"]
                                ),
                                form_key=str(body.form_key or ""),
                            )
                            raw_audit_record_keys.append(record_key)
                        continue
                    if kind == "migrate_legacy":
                        old_record_key = str(
                            action.get("legacy_record_key") or ""
                        )
                        record_key = str(action.get("record_key") or "")
                        await _migrate_ramp_record_identity(
                            cur,
                            old_record_key=old_record_key,
                            new_record_key=record_key,
                        )
                        await _upsert_ramp_source_row(
                            cur,
                            import_row=incoming_rows[
                                int(action["input_index"])
                            ],
                            record_key=record_key,
                            occurrence_ordinal=int(
                                action["occurrence_ordinal"]
                            ),
                            form_key=str(body.form_key or ""),
                            source_batch_id=source_batch_id,
                            revision=next_revision,
                            current_ts=current_ts,
                        )
                        affected_record_keys.extend(
                            (old_record_key, record_key)
                        )
                        continue
                    if kind in {
                        "new",
                        "amount_only_change",
                        "content_change",
                        "reactivate",
                    }:
                        record_key = str(action.get("record_key") or "")
                        incoming = incoming_rows[int(action["input_index"])]
                        if bool(action.get("manual_rebase_required")):
                            manual_rebases.append(
                                await _apply_manual_amount_rebase(
                                    cur,
                                    existing_row=existing_by_key[record_key],
                                    incoming_row=incoming,
                                    record_key=record_key,
                                    expected_plan=dict(
                                        action.get(
                                            "manual_rebase_plan"
                                        )
                                        or {}
                                    ),
                                )
                            )
                        await _upsert_ramp_source_row(
                            cur,
                            import_row=incoming,
                            record_key=record_key,
                            occurrence_ordinal=int(
                                action["occurrence_ordinal"]
                            ),
                            form_key=str(body.form_key or ""),
                            source_batch_id=source_batch_id,
                            revision=next_revision,
                            current_ts=current_ts,
                        )
                        affected_record_keys.append(record_key)
                        continue
                    if kind in {"retire", "retire_legacy"}:
                        record_key = str(
                            action.get("record_key")
                            or action.get("legacy_record_key")
                            or ""
                        )
                        await cur.execute(
                            """update source_transactions
                            set revision=%s,is_deleted=1,deleted_at=now(),
                              retirement_reason='complete_form_omission'
                            where source_key=%s and record_key=%s
                              and coalesce(is_deleted,0)=0""",
                            (next_revision, SOURCE_RAMP, record_key),
                        )
                        retired_record_keys.append(record_key)
                        affected_record_keys.append(record_key)

                if retired_record_keys:
                    # The active vendor index must retire atomically with the
                    # source. A later scope may publish first, and must not see
                    # another form's inactive identities as extra live results.
                    # The source, split edits and vendor overrides stay archived.
                    await retire_ramp_vendor_results(
                        cur, org_id=user.org_id, record_keys=retired_record_keys, revision=next_revision,
                    )

                # The source-import gate already fences the whole organization,
                # including newly unassigned sources and old/new candidates.
                # Raw-audit corrections change persisted source input even when
                # the reconciled financial fields and collection revision agree.
                if raw_audit_record_keys:
                    from .authority_jobs import refresh_raw_audit_fingerprints

                    await refresh_raw_audit_fingerprints(
                        cur, org_id=user.org_id, source_key=SOURCE_RAMP, record_keys=raw_audit_record_keys,
                    )
                if business_changed or raw_audit_record_keys:
                    await advance_input_revision(
                        cur, DependencyScope(org_id=user.org_id, global_write=True)
                    )

                receipt["manual_amount_rebases"] = manual_rebases
                receipt["raw_audit_record_keys"] = sorted(
                    set(raw_audit_record_keys)
                )
                readback_rows = await _load_ramp_repository_rows(cur)
                authoritative_readback = (
                    build_ramp_authoritative_readback(
                        before_rows=existing_rows,
                        after_rows=readback_rows,
                        actions=actions,
                    )
                )
                receipt["authoritative_readback"] = authoritative_readback
                payload["ramp_reconciliation"] = receipt
                await cur.execute(
                    """update business_mutations set payload=%s
                    where audit_id=%s""",
                    (Jsonb(payload), audit_id),
                )
                await cur.execute(
                    """
                    insert into source_import_batches(
                      source_batch_id,source_key,source_kind,source_detail,
                      rows_imported,rows_skipped,imported_at,raw_json,revision,
                      source_form_key,file_sha256,raw_multiset_hash,
                      canonical_multiset_hash,business_changed,receipt_status
                    ) values (
                      %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                    )
                    """,
                    (
                        source_batch_id,
                        SOURCE_RAMP,
                        source_kind,
                        str(body.source_detail or "").strip(),
                        rows_imported,
                        max(0, int(body.rows_skipped or 0)),
                        current_ts,
                        Jsonb(
                            {
                                "operation_id": operation_id,
                                "diagnostics_id": diagnostics_id,
                                "receipt": receipt,
                            }
                        ),
                        next_revision,
                        str(body.form_key or ""),
                        _ramp_file_sha256(body),
                        str(plan.get("raw_multiset_hash") or ""),
                        str(plan.get("canonical_multiset_hash") or ""),
                        business_changed,
                        receipt_status,
                    ),
                )

                source_meta, source_meta_revision = await _persist_source_success(
                    cur, source_key=SOURCE_RAMP, source_detail=str(body.source_detail or ""),
                    rows_imported=rows_imported,
                )

                client_id = str(
                    body.client_import_id or idempotency_key
                ).strip()
                await cur.execute(
                    """insert into cloud_source_import_versions(
                      org_id,source_key,version_id,client_id,imported_at,
                      affected_record_keys,rollback_payload_ref,created_at,
                      updated_at,revision,is_deleted,deleted_at,raw_json
                    ) values(
                      'local',%s,%s,%s,%s,%s,'',now()::text,now()::text,
                      1,0,null,%s
                    )""",
                    (
                        SOURCE_RAMP,
                        source_batch_id,
                        client_id,
                        datetime.now(UTC).isoformat(),
                        json.dumps(
                            sorted(set(affected_record_keys)),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        json.dumps(
                            {
                                "operation_id": operation_id,
                                "diagnostics_id": diagnostics_id,
                                "rows_imported": rows_imported,
                                "business_changed": business_changed,
                                "receipt_status": receipt_status,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    ),
                )

                queued_jobs: list[QueuedJob] = []
                if business_changed:
                    await cur.execute(
                        """select record_key,canonical_content_hash
                        from source_transactions
                        where source_key=%s and coalesce(is_deleted,0)=0
                        order by record_key""",
                        (SOURCE_RAMP,),
                    )
                    authoritative_rows = [
                        dict(item) for item in await cur.fetchall()
                    ]
                    source_content_hash = _source_snapshot_content_hash(
                        authoritative_rows
                    )
                    await cur.execute(
                        """insert into business_source_snapshot_manifests(
                          source_key,revision,content_hash,row_count,
                          source_batch_id,generated_at
                        ) values(%s,%s,%s,%s,%s,now())
                        on conflict(source_key) do update set
                          revision=excluded.revision,
                          content_hash=excluded.content_hash,
                          row_count=excluded.row_count,
                          source_batch_id=excluded.source_batch_id,
                          generated_at=excluded.generated_at""",
                        (
                            SOURCE_RAMP,
                            next_revision,
                            source_content_hash,
                            len(authoritative_rows),
                            source_batch_id,
                        ),
                    )
                    authoritative = {
                        "source_key": SOURCE_RAMP,
                        "source_batch_id": source_batch_id,
                        "row_count": len(authoritative_rows),
                        "content_hash": source_content_hash,
                        "business_changed": True,
                        "receipt_status": receipt_status,
                    }
                    await cur.execute(
                        """update business_revisions
                        set revision_scope='collection',entity_type=%s,
                          entity_id=%s,field_key='',current_value=%s,
                          modified_by=%s,modified_at=now(),content_hash=%s
                        where entity_key=%s""",
                        (
                            source_kind,
                            SOURCE_RAMP,
                            Jsonb(authoritative),
                            str(user.display_name or user.user_id),
                            source_content_hash,
                            entity_key,
                        ),
                    )
                    await _append_change_event(
                        cur,
                        body=MutationDryRunRequest(
                            operation="import",
                            entity_type=source_kind,
                            entity_id=SOURCE_RAMP,
                            base_revision=int(body.base_revision),
                            expected_revision=int(body.base_revision),
                            revision_scope="collection",
                            payload={
                                "source_key": SOURCE_RAMP,
                                "source_batch_id": source_batch_id,
                            },
                            client_mutation_id=str(
                                body.client_import_id or idempotency_key
                            ),
                            actor_session_id=str(
                                body.actor_session_id or ""
                            ),
                            idempotency_key=idempotency_key,
                        ),
                        user=user,
                        audit_id=audit_id,
                        operation_id=operation_id,
                        diagnostics_id=diagnostics_id,
                        revision=next_revision,
                        authoritative={**authoritative, "source_meta": _source_success_values(source_meta, source_meta_revision)},
                        content_hash=source_content_hash,
                    )
                    request_scope = None
                    if recognition_peers:
                        request_scope = {"source_records": [dict(source_key=sk, record_key=key)
                            for sk, key in sorted(set(record_scope) | {(SOURCE_RAMP, k) for k in affected_record_keys})]}
                    if source_scope_v2:
                        request_scope = {
                            "scope_version": 2, "scope_kind": "records", "global_reason": None,
                            "source_records": [{"source_key": sk, "record_key": key}
                                               for sk, key in sorted(set(record_scope) |
                                                   {(SOURCE_RAMP, k) for k in affected_record_keys})],
                            "allocation_membership": membership,
                            "source_contract_followup_v1": needs_contract_attribution,
                            "write_project_ids": [], "comparison_project_ids": comparison_projects,
                            "financial_scope_pending": True,
                        }
                    for job_type in impact.compute_jobs:
                        job_request_scope = _source_import_job_request_scope(job_type, request_scope)
                        job = QueuedJob(
                            job_id=uuid.uuid4().hex,
                            job_type=job_type,
                            cache_scopes=list(impact.cache_scopes),
                            project_ids=[],
                            source_key=SOURCE_RAMP,
                            source_batch_id=source_batch_id,
                            request_scope=job_request_scope,
                        )
                        queued_jobs.append(job)
                        await cur.execute(
                            """
                            insert into business_compute_jobs(
                              job_id,audit_id,operation_id,diagnostics_id,
                              job_type,cache_scopes,project_ids,source_key,
                              source_batch_id,source_detail,rows_imported,
                              rows_skipped,status,request_scope
                            ) values (
                              %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                            )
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
                                Jsonb(job_request_scope),
                            ),
                        )
                if not business_changed:
                    meta_values = _source_success_values(source_meta, source_meta_revision)
                    await _append_change_event(
                        cur, body=MutationDryRunRequest(
                            operation="refresh", entity_type="source_metadata", entity_id=SOURCE_RAMP,
                            client_mutation_id=body.client_import_id,
                            revision_scope="collection", payload={"source_key": SOURCE_RAMP},
                        ), user=user, audit_id=audit_id, operation_id=operation_id,
                        diagnostics_id=diagnostics_id, revision=source_meta_revision,
                        authoritative={"source_meta": meta_values},
                        content_hash=hashlib.sha256(_authoritative_json_dump(meta_values).encode()).hexdigest(),
                    )
                response = SourceImportResponse(
                    revision=next_revision,
                    source_kind=body.source_kind,
                    source_key=SOURCE_RAMP,
                    source_batch_id=source_batch_id,
                    rows_imported=rows_imported,
                    rows_skipped=body.rows_skipped,
                    source_meta=source_meta,
                    operation_id=operation_id,
                    diagnostics_id=diagnostics_id,
                    impacted=impact,
                    queued_jobs=queued_jobs,
                    business_changed=business_changed,
                    receipt_status=receipt_status,
                    ramp_reconciliation=receipt,
                    authoritative_readback=authoritative_readback,
                )
                payload = _source_import_payload_with_response(payload, response)
                await cur.execute(
                    """update business_mutations set payload=%s
                    where audit_id=%s""",
                    (Jsonb(payload), audit_id),
                )
        return response

    async def import_source(
        self,
        body: SourceImportRequest,
        *,
        user: UserContext,
        impact: ImpactRule,
        operation_id: str,
        diagnostics_id: str,
        original_form_receipt=None,
        native_batch=None,
    ) -> SourceImportResponse:
        from .original_form_refresh import scheduled_receipt_authority
        scheduled_original_forms = scheduled_receipt_authority(original_form_receipt)
        if native_batch is not None:
            from .native_approval_import import NativeBatch, NativeSchedulePage
            if type(native_batch) is not NativeBatch or original_form_receipt is not None:
                raise ValueError("native_approval_import_binding_invalid")
            scheduled_original_forms = native_batch.schedule_page
            if scheduled_original_forms is not None and type(scheduled_original_forms) is not NativeSchedulePage:
                raise ValueError("native_approval_schedule_denied")
        if scheduled_original_forms is not None and (body.source_key not in {"payment_lark", "speed_lark"}
                or body.actor_session_id != "" or body.capture is None or body.rows):
            raise ValueError("scheduled_original_form_authorization_denied")
        refresh_options = ({"scheduled_original_forms": scheduled_original_forms}
                           if scheduled_original_forms is not None else {})
        if impact.operation == "*":
            raise UnknownImpact
        source_key = str(body.source_key or "").strip()
        if not source_key:
            raise ValueError("source_key is required")
        from psycopg.types.json import Jsonb

        source_kind = str(body.source_kind or "").strip()
        if source_kind != "source_rows":
            raise UnknownImpact
        if source_key == SOURCE_RAMP:
            from .models import SourceDeltaCommitRequest

            if isinstance(body, SourceDeltaCommitRequest):
                raise ValueError("Ramp delta imports require the identity reconciliation commit path")
            return await self._import_ramp_source(
                body,
                user=user,
                impact=impact,
                operation_id=operation_id,
                diagnostics_id=diagnostics_id,
            )
        entity_key = f"{source_kind}:{source_key}"
        idempotency_key = str(body.idempotency_key or body.client_import_id or "").strip()
        request_payload = _source_import_request_payload(body)
        source_batch_id = uuid.uuid4().hex
        payload = dict(request_payload)
        payload["source_batch_id"] = source_batch_id
        current_ts = datetime.now(UTC).timestamp()
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await self._lock_mutation_idempotency_key(cur, idempotency_key)
                existing = await self._mutation_by_idempotency_key(cur, idempotency_key)
                if existing is not None:
                    if scheduled_original_forms is not None:
                        from .original_form_authorization import require_scheduled_owner
                        await require_scheduled_owner(scheduled_original_forms, self.source_refresh,
                            user=user, session_id=body.actor_session_id, source_key=source_key, cursor=cur)
                    _assert_idempotent_request_matches(
                        existing,
                        user_id=user.user_id,
                        operation="import",
                        entity_type=source_kind,
                        entity_id=source_key,
                        payload=request_payload,
                        stored_payload=_stored_source_import_request_payload(
                            existing.get("payload")
                        ),
                    )
                    return await self._source_import_response_from_row(cur, existing)
                from .dependency_scopes import (
                    DependencyScope,
                    lock_global_scope,
                    lock_source_import_inputs,
                )
                from .recovery_inputs import advance_input_revision

                await lock_source_import_inputs(cur, org_id=user.org_id)
                refresh_store = getattr(self, "source_refresh", None)
                refresh_context = None
                if source_key in {"speed_lark", "payment_lark"}:
                    if refresh_store is not None:
                        refresh_context = await refresh_store.validate(cur, body, user=user,
                            session_id=body.actor_session_id, **refresh_options)
                    elif body.capture is not None:
                        raise MutationRejected(409, "source_refresh_unavailable", "Collection coordination is unavailable")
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
                from .models import SourceDeltaCommitRequest
                from .source_import_changes import plan_source_delta_changes

                delta_import = isinstance(body, SourceDeltaCommitRequest)
                changes = (await plan_source_delta_changes(cur, body, org_id=user.org_id) if delta_import
                           else await plan_source_import_changes(cur, body))
                from .lark_source_reconciliation import reconcile_lark_import

                changes, source_conflicts, source_identity_mappings = await reconcile_lark_import(
                    cur, body, changes, org_id=user.org_id, refresh_context=refresh_context)
                if delta_import and body.preview_hash:
                    from .source_import_changes import source_delta_preview

                    preview = source_delta_preview(body, changes, source_conflicts, source_identity_mappings)
                    if body.preview_hash != preview.preview_hash:
                        raise MutationRejected(409, "source_preview_changed",
                            "Source differences changed; preview again before confirming")
                if source_conflicts and (not delta_import or body.inventory.protocol != "source.delta.lark.v2"):
                    # Legacy clients do not understand partial-conflict receipts.
                    # Roll back rather than let them display an ambiguous success.
                    raise MutationRejected(409, "lark_source_conflict_requires_client_update",
                        "Lark source conflicts require a client that supports explicit conflict results")
                if original_form_receipt is not None:
                    from .original_form_refresh import admit_original_form_receipt
                    changes = await admit_original_form_receipt(
                        cur, original_form_receipt, body=body, user=user, changes=changes)
                native_failures = {}
                if native_batch is not None:
                    from .native_approval_import import apply_archived_batch
                    changes, native_failures = await apply_archived_batch(cur, native_batch, body, changes, user=user)
                payload["source_conflicts"] = source_conflicts
                payload["source_identity_mappings"] = source_identity_mappings
                payload["source_change_counts"] = changes.observation(
                    input_rows=len(body.inventory.items) if delta_import else len(body.rows))
                business_changed = changes.business_changed
                from .source_import_changes import supports_resolved_source_scope

                source_scope_v2 = business_changed and await supports_resolved_source_scope(
                    cur, org_id=user.org_id, source_key=source_key,
                    record_keys=sorted({str(row["record_key"]).strip() for row in changes.changed_rows}
                                       | set(changes.removed_keys)))
                source_comparison_projects = []
                record_scope = tuple(sorted({(source_key,str(row["record_key"])) for row in changes.changed_rows}
                                            | {(source_key,k) for k in changes.removed_keys}))
                membership = []
                if business_changed:
                    await cur.execute("select to_regclass('business_source_contract_rebuilds') is not null as available")
                    has_contracts = (await cur.fetchone())["available"]
                    if has_contracts:
                        await cur.execute("""select exists(select 1 from cloud_contract_ledger where org_id=%s
                            and coalesce(is_deleted,0)=0 and nullif(raw_json::text,'')::jsonb ? '_source_contract') as active""",
                            (user.org_id,))
                        has_contracts = (await cur.fetchone())["active"]
                    if source_scope_v2 or has_contracts or source_key in {"payment_lark", "speed_lark"}:
                        from .source_import_changes import incoming_project_candidates
                        incoming_groups = set()
                        recognition_peers = set()
                        incoming_projects = await incoming_project_candidates(cur,source_key=source_key,
                            rows=changes.changed_rows, allocation_groups=incoming_groups,
                            recognition_peers=recognition_peers, removed_keys=changes.removed_keys,
                            previous_captions=changes.previous_project_captions,
                            peers_only=not (source_scope_v2 or has_contracts))
                        record_scope = tuple(sorted(set(record_scope) | recognition_peers))
                        if has_contracts:
                            from .flow_contract_scope import expand_payment_scope
                            membership = [(source_key,*item) for item in sorted(incoming_groups)]
                            record_scope = await expand_payment_scope(cur,record_scope,membership)
                if source_scope_v2:
                    from .dependency_scopes import _expand_scope
                    old_scope = await _expand_scope(cur, org_id=user.org_id, records=record_scope,
                        projects=incoming_projects,
                        numbers=tuple(str(row.get("request_no") or "").strip() for row in changes.changed_rows),
                        ramp=source_key == "ramp", expand_ledgers=True)
                    source_comparison_projects = list(old_scope.project_ids)
                if business_changed and not source_scope_v2:
                    await lock_global_scope(cur, org_id=user.org_id)
                next_revision = current_revision + int(business_changed)
                receipt_status = RAMP_RECEIPT_APPLIED if business_changed else RAMP_RECEIPT_AUDIT_ONLY
                payload.update(business_changed=business_changed, receipt_status=receipt_status)
                audit_id = uuid.uuid4().hex
                if business_changed:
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
                        impact,
                        expected_revision,
                        revision_scope,
                        field_key
                    )
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                        int(body.base_revision),
                        "collection",
                        "",
                    ),
                )
                if source_scope_v2:
                    from .source_flow_preparation import prepare_source_flow_images

                    await prepare_source_flow_images(cur, user=user, operation_id=operation_id, audit_id=audit_id,
                        source_records=record_scope,
                        project_ids=tuple(source_comparison_projects))
                affected_record_keys = list(changes.removed_keys)
                if changes.removed_keys:
                    await cur.execute(
                        """update source_transactions
                        set revision=%s,is_deleted=1,deleted_at=now()
                        where source_key=%s and record_key=any(%s::text[])
                          and coalesce(is_deleted,0)=0""",
                        (next_revision, source_key, changes.removed_keys),
                    )
                rows_imported = changes.accepted_count
                # Each bounded batch is one UPSERT statement. Import planning
                # has already retained the last row for each source identity.
                source_upsert_sql = (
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
                            source_batch_id,
                            revision,
                            is_deleted,
                            deleted_at
                        )
                        values {values}
                        on conflict(source_key,record_key) do update set
                            flow_type=excluded.flow_type,
                            request_no=excluded.request_no,
                            status=excluded.status,
                            desc_project=excluded.desc_project,
                            has_attachment=excluded.has_attachment,
                            url=excluded.url,
                            attachment_count=excluded.attachment_count,
                            desc_reason=excluded.desc_reason,
                            desc_details=excluded.desc_details,
                            desc_cost_code=excluded.desc_cost_code,
                            sw_cost_code=excluded.sw_cost_code,
                            payer=excluded.payer,
                            payee=excluded.payee,
                            amount=excluded.amount,
                            flow_split_amount=excluded.flow_split_amount,
                            sw_split_amount=excluded.sw_split_amount,
                            d_door_numbers=excluded.d_door_numbers,
                            fg_door_numbers=excluded.fg_door_numbers,
                            desc_project_addr=excluded.desc_project_addr,
                            sw_project_addr=excluded.sw_project_addr,
                            split_row_type=excluded.split_row_type,
                            split_basis=excluded.split_basis,
                            remark=excluded.remark,
                            source_artifact_path=excluded.source_artifact_path,
                            source_sheet=excluded.source_sheet,
                            source_row=excluded.source_row,
                            source_record_id=excluded.source_record_id,
                            imported_at=excluded.imported_at,
                            updated_at=excluded.updated_at,
                            raw_json=excluded.raw_json,
                            source_batch_id=excluded.source_batch_id,
                            revision=excluded.revision,
                            is_deleted=0,
                            deleted_at=null
                        """
                )
                source_value_template = "(" + ",".join(["%s"] * 34) + ",0,null)"

                def source_rows():
                    for import_row in changes.changed_rows:
                        record_key = str(import_row.get("record_key") or "").strip()
                        if not record_key:
                            continue
                        normalized = {name: import_row.get(name) for name in FLOW_TRANSACTION_COLUMNS}
                        normalized["record_key"] = record_key
                        normalized["source_key"] = source_key
                        normalized["updated_at"] = normalized.get("updated_at") or current_ts
                        normalized["imported_at"] = normalized.get("imported_at") or current_ts
                        raw_json = _flow_raw_json_payload(normalized.get("raw_json"), import_row)
                        values = (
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
                            _flow_text(normalized.get("source_record_id"))
                            or str(record_id_for_key(record_key)),
                            _flow_float(normalized.get("imported_at"), current_ts),
                            _flow_float(normalized.get("updated_at"), current_ts),
                            Jsonb(raw_json),
                            source_batch_id,
                            next_revision,
                        )
                        affected_record_keys.append(record_key)
                        yield values

                if len(changes.changed_rows) >= 1000:
                    await _copy_source_import_rows(cur, source_upsert_sql, source_rows())
                else:
                    source_rows_batch = []
                    for values in source_rows():
                        source_rows_batch.append(values)
                        if len(source_rows_batch) == 100:
                            await execute_values(cur, source_upsert_sql, source_rows_batch, template=source_value_template)
                            source_rows_batch.clear()
                    if source_rows_batch:
                        await execute_values(cur, source_upsert_sql, source_rows_batch, template=source_value_template)
                # Keep submitted source identity independent of compute/OCC
                # revisions. The existing exclusive import gate also covers
                # sources that have no project leaf or candidate mapping yet.
                if business_changed:
                    await advance_input_revision(
                        cur, DependencyScope(org_id=user.org_id, global_write=True)
                    )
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
                        raw_json,
                        business_changed,
                        receipt_status
                    )
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    on conflict(source_batch_id) do update set
                        source_key = excluded.source_key,
                        source_kind = excluded.source_kind,
                        source_detail = excluded.source_detail,
                        rows_imported = excluded.rows_imported,
                        rows_skipped = excluded.rows_skipped,
                        imported_at = excluded.imported_at,
                        raw_json = excluded.raw_json,
                        business_changed = excluded.business_changed,
                        receipt_status = excluded.receipt_status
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
                        business_changed,
                        receipt_status,
                    ),
                )
                source_meta, source_meta_revision = await _persist_source_success(
                    cur, source_key=source_key, source_detail=str(body.source_detail or ""),
                    rows_imported=rows_imported,
                    conflict_count=len(source_conflicts),
                )
                client_id = str(body.client_import_id or idempotency_key).strip()
                await cur.execute(
                    """insert into cloud_source_import_versions(
                        org_id,source_key,version_id,client_id,imported_at,
                        affected_record_keys,rollback_payload_ref,created_at,updated_at,
                        revision,is_deleted,deleted_at,raw_json
                    ) values('local',%s,%s,%s,%s,%s,'',now()::text,now()::text,1,0,null,%s)
                    on conflict(org_id,source_key,version_id,client_id) do update set
                        imported_at=excluded.imported_at,
                        affected_record_keys=excluded.affected_record_keys,
                        updated_at=now()::text,
                        revision=cloud_source_import_versions.revision+1,
                        is_deleted=0,deleted_at=null,raw_json=excluded.raw_json""",
                    (
                        source_key,
                        source_batch_id,
                        client_id,
                        datetime.now(UTC).isoformat(),
                        json.dumps(
                            sorted(set(affected_record_keys)),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        json.dumps(
                            {
                                "operation_id": operation_id,
                                "diagnostics_id": diagnostics_id,
                                "rows_imported": rows_imported,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    ),
                )
                if business_changed:
                    from .source_import_changes import (
                        persist_source_content_fingerprints,
                        source_content_root,
                    )

                    await persist_source_content_fingerprints(cur, source_key=source_key,
                        record_keys=[str(item["record_key"]).strip() for item in changes.changed_rows])
                    source_content_hash, source_row_count = await source_content_root(
                        cur, org_id=user.org_id, source_key=source_key)
                    await cur.execute(
                        """insert into business_source_snapshot_manifests(
                            source_key,revision,content_hash,row_count,source_batch_id,hash_schema,generated_at
                        ) values (%s,%s,%s,%s,%s,'source.content.root.v1',now())
                        on conflict(source_key) do update set
                            revision=excluded.revision,content_hash=excluded.content_hash,
                            row_count=excluded.row_count,source_batch_id=excluded.source_batch_id,
                            hash_schema=excluded.hash_schema,generated_at=excluded.generated_at""",
                        (
                            source_key,
                            next_revision,
                            source_content_hash,
                            source_row_count,
                            source_batch_id,
                        ),
                    )
                    await cur.execute(
                        """update business_revisions set revision_scope='collection',
                        entity_type=%s,entity_id=%s,field_key='',current_value=%s,
                        modified_by=%s,modified_at=now(),content_hash=%s
                        where entity_key=%s""",
                        (
                            source_kind,
                            source_key,
                            Jsonb(
                                {
                                    "source_key": source_key,
                                    "source_batch_id": source_batch_id,
                                    "row_count": source_row_count,
                                    "hash_schema": "source.content.root.v1",
                                    "content_hash": source_content_hash,
                                }
                            ),
                            str(user.display_name or user.user_id),
                            source_content_hash,
                            entity_key,
                        ),
                    )
                    await _append_change_event(
                        cur,
                        body=MutationDryRunRequest(
                            operation="import",
                            entity_type=source_kind,
                            entity_id=source_key,
                            base_revision=int(body.base_revision),
                            expected_revision=int(body.base_revision),
                            revision_scope="collection",
                            payload={"source_key": source_key, "source_batch_id": source_batch_id},
                            client_mutation_id=str(body.client_import_id or idempotency_key),
                            actor_session_id=str(body.actor_session_id or ""),
                            idempotency_key=idempotency_key,
                        ),
                        user=user,
                        audit_id=audit_id,
                        operation_id=operation_id,
                        diagnostics_id=diagnostics_id,
                        revision=next_revision,
                        authoritative={
                            "source_meta": _source_success_values(source_meta, source_meta_revision),
                            "source_key": source_key,
                            "source_batch_id": source_batch_id,
                            "row_count": source_row_count,
                            "hash_schema": "source.content.root.v1",
                            "content_hash": source_content_hash,
                        },
                        content_hash=source_content_hash,
                    )
                queued_jobs: list[QueuedJob] = []
                request_scope = {"source_records":[{"source_key":s,"record_key":k} for s,k in record_scope]}
                if membership:
                    request_scope["allocation_membership"] = membership
                if source_scope_v2:
                    request_scope.update(scope_version=2, scope_kind="records", global_reason=None,
                        write_project_ids=[], comparison_project_ids=source_comparison_projects,
                        financial_scope_pending=True, source_contract_followup_v1=has_contracts)
                vendor_repair_scope = False
                refresh_jobs = impact.compute_jobs if business_changed else ()
                # Native pages already enqueue supplier resolution on actual input changes.
                # Replaying one page must not repair unrelated records across the source.
                if not business_changed and native_batch is None:
                    from .supplier_master import supplement_refresh_suppliers

                    repair_job = {"job_id": operation_id, "operation_id": operation_id,
                                  "diagnostics_id": diagnostics_id}
                    supplemented = await supplement_refresh_suppliers(cur, repair_job, source_key=source_key)
                    if supplemented:
                        records = repair_job.get("_supplemented_source_records", [])
                        supported = bool(records)
                        for key in sorted({row["source_key"] for row in records}):
                            supported = supported and await supports_resolved_source_scope(cur, org_id=user.org_id,
                                source_key=key, record_keys=[row["record_key"] for row in records if row["source_key"] == key])
                        if supported:
                            from .dependency_scopes import _expand_scope

                            scope = await _expand_scope(cur, org_id=user.org_id,
                                records=tuple((row["source_key"], row["record_key"]) for row in records),
                                expand_ledgers=True, ramp=any(row["source_key"] == "ramp" for row in records))
                            request_scope = {"scope_version": 2, "scope_kind": "records", "global_reason": None,
                                "source_records": records, "write_project_ids": [],
                                "comparison_project_ids": list(scope.project_ids), "financial_scope_pending": True,
                                "vendor_input_repair": True}
                            vendor_repair_scope = True
                        else:
                            await lock_global_scope(cur, org_id=user.org_id)
                        refresh_jobs = ("rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups")
                for job_type in refresh_jobs:
                    job_request_scope = _source_import_job_request_scope(job_type, request_scope if business_changed or vendor_repair_scope else {})
                    job = QueuedJob(
                        job_id=uuid.uuid4().hex,
                        job_type=job_type,
                        cache_scopes=list(impact.cache_scopes),
                        project_ids=[],
                        source_key="" if vendor_repair_scope else source_key,
                        source_batch_id=source_batch_id if business_changed else "",
                        request_scope=job_request_scope,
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
                            status,
                            request_scope
                        )
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                            Jsonb(job_request_scope),
                        ),
                    )
                if not business_changed:
                    meta_values = _source_success_values(source_meta, source_meta_revision)
                    await _append_change_event(
                        cur, body=MutationDryRunRequest(
                            operation="refresh", entity_type="source_metadata", entity_id=source_key,
                            client_mutation_id=body.client_import_id,
                            revision_scope="collection", payload={"source_key": source_key},
                        ), user=user, audit_id=audit_id, operation_id=operation_id,
                        diagnostics_id=diagnostics_id, revision=source_meta_revision,
                        authoritative={"source_meta": meta_values},
                        content_hash=hashlib.sha256(_authoritative_json_dump(meta_values).encode()).hexdigest(),
                    )
                original_form_readback = ({"native_approval_failures": native_failures}
                                          if native_batch is not None else {})
                if original_form_receipt is not None:
                    from .original_form_refresh import original_form_commit_state
                    original_form_readback["original_form_refresh"] = await original_form_commit_state(
                        cur, original_form_receipt, user=user, source_key=source_key)
                response = SourceImportResponse(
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
                    business_changed=business_changed,
                    receipt_status=receipt_status,
                    source_conflicts=source_conflicts,
                    source_identity_mappings=source_identity_mappings,
                    changed_record_keys=sorted({str(item["record_key"]) for item in changes.changed_rows}),
                    original_form_record_keys=sorted(original_form_receipt.packets) if original_form_receipt is not None else [],
                    authoritative_readback=original_form_readback,
                )
                payload = _source_import_payload_with_response(payload, response)
                await cur.execute(
                    """update business_mutations set payload=%s
                    where audit_id=%s""",
                    (Jsonb(payload), audit_id),
                )
                if refresh_context is not None:
                    await refresh_store.finish(cur, refresh_context, user=user,
                        session_id=body.actor_session_id, audit_id=audit_id, source_batch_id=source_batch_id,
                        **refresh_options)
        return response

    async def source_delta_result(self, body, *, user):
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                # Wait for an in-flight attempt with this identity to commit or
                # roll back before reporting that no result exists.
                await self._lock_mutation_idempotency_key(cur, body.idempotency_key)
                row = await self._mutation_by_idempotency_key(cur, body.idempotency_key)
                if (row is None or user.org_id != "local" or row["user_id"] != user.user_id
                    or row["entity_type"] != "source_rows" or row["entity_id"] != body.source_key
                    or row["operation"] != "import"):
                    return None
                return await self._source_import_response_from_row(cur, row)

    async def commit_source_delta(self, body, *, user, impact, operation_id, diagnostics_id):
        from .models import SourceDeltaCommitRequest

        if not isinstance(body, SourceDeltaCommitRequest):
            raise ValueError("source delta commit requires a validated inventory")
        return await self.import_source(body, user=user, impact=impact,
            operation_id=operation_id, diagnostics_id=diagnostics_id)

    async def preview_source_delta(self, body, *, user, scheduled_original_forms=None):
        from .lark_source_reconciliation import reconcile_lark_import
        from .source_import_changes import plan_source_delta_changes, source_delta_preview

        if scheduled_original_forms is not None and (body.source_key not in {"payment_lark", "speed_lark"}
                or body.actor_session_id != "" or body.capture is None or body.rows):
            raise ValueError("scheduled_original_form_authorization_denied")

        if body.source_key == "ramp":
            raise ValueError("Ramp requires its dedicated identity reconciliation preview")
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                if scheduled_original_forms is None:
                    await cur.execute("set transaction isolation level repeatable read read only")
                refresh_context = None
                store = getattr(self, "source_refresh", None)
                if body.capture is not None and store is None:
                    raise MutationRejected(409, "source_refresh_unavailable", "Collection coordination is unavailable")
                if store is not None and body.source_key in {"speed_lark", "payment_lark"}:
                    refresh_context = await store.validate(cur, body, user=user,
                        session_id=body.actor_session_id, lock=False,
                        **({"scheduled_original_forms": scheduled_original_forms} if scheduled_original_forms is not None else {}))
                changes = await plan_source_delta_changes(cur, body, org_id=user.org_id)
                changes, conflicts, mappings = await reconcile_lark_import(
                    cur, body, changes, org_id=user.org_id, lock_rows=False, refresh_context=refresh_context)
                return source_delta_preview(body, changes, conflicts, mappings)

    async def compare_source_inventory(self, body, *, user, actor_session_id="", scheduled_original_forms=None):
        from .source_import_changes import compare_source_inventory

        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                if body.capture is not None:
                    from .dependency_scopes import lock_source_import_inputs

                    store = getattr(self, "source_refresh", None)
                    if store is None:
                        raise MutationRejected(409, "source_refresh_unavailable", "Collection coordination is unavailable")
                    await lock_source_import_inputs(cur, org_id=user.org_id)
                    await store.validate(cur, body, user=user, session_id=actor_session_id, seal=True,
                        **({"scheduled_original_forms": scheduled_original_forms} if scheduled_original_forms is not None else {}))
                else:
                    if scheduled_original_forms is not None:
                        raise ValueError("scheduled_original_form_capture_required")
                    await cur.execute("set transaction isolation level repeatable read read only")
                    store = getattr(self, "source_refresh", None)
                    if store is not None and body.source_key in {"speed_lark", "payment_lark"}:
                        await store.validate(cur, body, user=user, session_id=actor_session_id, lock=False)
                return await compare_source_inventory(cur, body, org_id=user.org_id)

    async def source_revision(self, *, source_kind: str, source_key: str) -> int:

        entity_key = f"{str(source_kind or '').strip()}:{str(source_key or '').strip()}"
        conn = await self._pool.acquire()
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

    async def validate_supplier_import(self, rows, *, trusted_master_source=False):
        """Reject invalid explicit codes before offering an import confirmation."""
        from .supplier_master import supplier_import_identities
        from .supplier_scope_codes import supplier_import_defaults

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await supplier_import_defaults(cur, rows)
                await supplier_import_identities(cur, rows, trusted_master_source=trusted_master_source)

    async def preview_source_import(
        self,
        *,
        source_key: str,
        import_mode: str,
        incoming_record_keys: tuple[str, ...] = (),
        incoming_rows: tuple[dict[str, object], ...] = (),
        form_key: str = "",
        ramp_resolutions: tuple[dict[str, object], ...] = (),
        file_sha256: str = "",
        staging_contract: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Report identity preservation and unsafe snapshot omissions, read-only."""
        if str(source_key) == SOURCE_RAMP:
            conn = await self._pool.acquire()
            async with conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """select revision from business_revisions
                        where entity_key=%s for share""",
                        ("source_rows:ramp",),
                    )
                    revision_row = await cur.fetchone()
                    current_revision = (
                        int(revision_row["revision"])
                        if revision_row is not None
                        else 0
                    )
                    existing_rows = await _load_ramp_repository_rows(cur)
                    plan = _ramp_repository_plan(
                        existing_rows=existing_rows,
                        incoming_rows=[
                            dict(row) for row in incoming_rows
                        ],
                        form_key=form_key,
                        resolutions=[
                            dict(item) for item in ramp_resolutions
                        ],
                        file_sha256=file_sha256,
                        staging_contract=staging_contract,
                    )
            return _ramp_preview_payload(
                plan=plan,
                existing_rows=existing_rows,
                current_revision=current_revision,
            )
        incoming = {str(key) for key in incoming_record_keys if str(key)}
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select record_key from source_transactions
                    where source_key=%s and coalesce(is_deleted,0)=0""",
                    (str(source_key),),
                )
                existing = {str(row["record_key"]) for row in await cur.fetchall()}
                missing = existing - incoming if import_mode == "snapshot" else set()
                unsafe: set[str] = set()
                if missing:
                    ordered_missing = sorted(missing)
                    await cur.execute(
                        """select distinct record_key from split_rows
                        where org_id='local' and record_key=any(%s::text[])
                          and coalesce(is_deleted,0)=0 and coalesce(is_user_modified,0)=1""",
                        (ordered_missing,),
                    )
                    unsafe.update(str(row["record_key"]) for row in await cur.fetchall())
                    await cur.execute(
                        """select distinct reference_key from business_adjustment_history
                        where reference_key=any(%s::text[])""",
                        (ordered_missing,),
                    )
                    unsafe.update(str(row["reference_key"]) for row in await cur.fetchall())
        return {
            "existing_rows": len(existing),
            "reliable_matches": len(existing & incoming),
            "new_rows": len(incoming - existing),
            "missing_rows": len(missing),
            "missing_record_keys": sorted(missing)[:100],
            "unsafe_manual_state_migrations": sorted(unsafe)[:100],
        }

    async def permission_rules(self, *, user_id: str, action: str) -> list[PermissionRule]:

        conn = await self._pool.acquire()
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

        conn = await self._pool.acquire()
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

        conn = await self._pool.acquire()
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

        counts = QueueCounts()
        conn = await self._pool.acquire()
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
            elif status == "leased":
                counts.leased = count
            elif status == "running":
                counts.running = count
            elif status == "failed":
                counts.failed = count
            elif status == "succeeded":
                counts.succeeded = count
            elif status == "dead":
                counts.dead = count
            elif status == "done":
                counts.done = count
            elif status == "cancelled":
                counts.cancelled = count
        return counts

    async def queue_compute_job(
        self,
        body: ComputeJobStartRequest,
        *,
        user: UserContext,
        operation_id: str,
        diagnostics_id: str,
    ) -> ComputeJobResponse:
        from psycopg.types.json import Jsonb

        from .deferred_project_publication import publication_request_scope

        clean_job_type = str(body.job_type or "").strip()
        if clean_job_type not in KNOWN_JOB_TYPES:
            raise MutationRejected(400, "unknown_job_type", "compute job type is not registered")
        if {"mutation_entity_type", "dependency_global", "candidate_change", "financial_change",
            "requires_supplier_rollup", "scope_version", "scope_kind", "write_project_ids",
            "comparison_project_ids", "global_reason", "financial_scope_pending", "vendor_input_repair",
            "financial_changed_leaf_rows", "work_counts_version", "recognition_policy_upgrade",
            "recognition_compensates_job_id", "recognition_runtime_policy", "source_records",
            "split_compensation", "source_schedule_import", "source_contract_followup_v1",
            "source_contract_attribution_stage", "source_global_vendor_job_id", "source_contract_changed_ids"} & body.scope.keys():
            raise MutationRejected(400, "invalid_compute_scope", "dependency classification is server-owned")
        project_ids = _trusted_compute_job_project_ids(body, user)
        if clean_job_type == APPLY_AI_COST_ANALYSIS_JOB_TYPE:
            try:
                validate_apply_ai_request_payload(body.payload)
            except ApplyAiCostAnalysisRequestError as exc:
                raise MutationRejected(400, "invalid_apply_ai_payload", str(exc)) from exc
            if not project_ids:
                raise MutationRejected(
                    403,
                    "project_access_denied",
                    "authenticated user has no project grant for AI analysis apply",
                )
        if not _user_can_access_compute_job(project_ids, user):
            raise MutationRejected(403, "project_access_denied", "user cannot start this compute job")
        idempotency_key = str(body.idempotency_key or "").strip()
        source_key = body.resolved_source_key()
        source_batch_id = body.resolved_source_batch_id()
        compensation = "recognition_compensates_job_id" in body.payload
        if compensation and (clean_job_type != "rebuild_vendor_resolution" or project_ids
                or source_key or source_batch_id or body.scope):
            raise MutationRejected(400, "invalid_recognition_compensation", "compensation requires the global vendor job")
        entity_key = f"job:{clean_job_type}:{','.join(project_ids) or source_key or '__org__'}"
        request_payload = body.model_dump(mode="python")
        if body.split_compensation is None:
            request_payload.pop("split_compensation", None)
        else:
            # Preserve pre-successor request identities on exact idempotent replay.
            for field in ("predecessor_job_id", "expected_predecessor_output_revision"):
                if request_payload["split_compensation"][field] is None:
                    request_payload["split_compensation"].pop(field)
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                if body.split_compensation is not None:
                    from .split_compensation import authorize_split_compensation

                    await authorize_split_compensation(cur, user)
                if compensation:
                    from .vendor_supplier_jobs import authorize_recognition_compensation

                    await authorize_recognition_compensation(cur, user)
                await self._lock_mutation_idempotency_key(cur, idempotency_key)
                existing_mutation = await self._mutation_by_idempotency_key(
                    cur, idempotency_key
                )
                if existing_mutation is not None:
                    _assert_idempotent_request_matches(
                        existing_mutation,
                        user_id=user.user_id,
                        operation="start",
                        entity_type="compute_job",
                        entity_id="",
                        entity_key=entity_key,
                        payload=request_payload,
                    )
                    await cur.execute(
                        "select * from business_compute_jobs where audit_id=%s and job_type=%s",
                        (str(existing_mutation.get("audit_id") or ""), clean_job_type),
                    )
                    existing = await cur.fetchone()
                    if existing is None:
                        raise MutationRejected(
                            409,
                            "idempotency_record_incomplete",
                            "idempotent compute job record is incomplete",
                        )
                    return ComputeJobResponse(**_visible_compute_job_summary(
                        {**existing, "owner_user_id": user.user_id}, user).model_dump())
                if idempotency_key:
                    await cur.execute(
                        "select * from business_compute_jobs where idempotency_key=%s",
                        (idempotency_key,),
                    )
                    existing = await cur.fetchone()
                    if existing is not None:
                        raise MutationRejected(
                            409,
                            "idempotency_record_incomplete",
                            "idempotent compute job audit record is incomplete",
                        )
                audit_id = uuid.uuid4().hex
                job_id = uuid.uuid4().hex
                request_scope = body.scope
                if body.split_compensation is not None:
                    from .split_compensation import prepare_split_compensation

                    await self._lock_mutation_idempotency_key(cur,
                        "split-compensation:" + body.split_compensation.compensates_job_id)
                    request_scope = await prepare_split_compensation(
                        cur, body.split_compensation, user=user)
                if compensation:
                    from .vendor_supplier_jobs import prepare_recognition_compensation

                    request_scope = await prepare_recognition_compensation(cur,
                        target=body.payload["recognition_compensates_job_id"],
                        expected_revision=body.payload.get("expected_revision"))
                await cur.execute(
                    """insert into business_mutations(
                        audit_id,operation_id,diagnostics_id,user_id,entity_key,
                        client_mutation_id,actor_session_id,idempotency_key,operation,
                        entity_type,entity_id,base_revision,revision,guard_revisions,
                        payload,impact,authoritative_result,expected_revision,
                        revision_scope,field_key
                    ) values (%s,%s,%s,%s,%s,%s,'',%s,'start','compute_job',%s,
                              0,0,'{}'::jsonb,%s,'{}'::jsonb,%s,0,'collection','')""",
                    (
                        audit_id,
                        operation_id,
                        diagnostics_id,
                        user.user_id,
                        entity_key,
                        idempotency_key,
                        idempotency_key,
                        job_id,
                        Jsonb(request_payload),
                        Jsonb({"job_id": job_id, "status": "queued"}),
                    ),
                )
                await cur.execute(
                    """insert into business_compute_jobs(
                        job_id,audit_id,operation_id,diagnostics_id,job_type,
                        cache_scopes,project_ids,source_key,source_batch_id,
                        source_detail,rows_imported,rows_skipped,status,idempotency_key,
                        request_scope,request_payload,client_job_id
                    ) values (%s,%s,%s,%s,%s,'[]'::jsonb,%s,%s,%s,'',0,0,'queued',%s,%s,%s,%s)
                    returning *""",
                    (
                        job_id,
                        audit_id,
                        operation_id,
                        diagnostics_id,
                        clean_job_type,
                        Jsonb(list(project_ids)),
                        source_key,
                        source_batch_id,
                        idempotency_key,
                        Jsonb(publication_request_scope(clean_job_type, request_scope)),
                        Jsonb(body.payload),
                        str(body.client_job_id or "").strip(),
                    ),
                )
                row = await cur.fetchone()
                if compensation:
                    from .file_imports import _queue_jobs
                    from .impact import ImpactGraph

                    impact = ImpactGraph().resolve("upsert", "vendor_master").model_copy(update={
                        "compute_jobs": ["recalculate_supplier_rollups", "recalculate_project_rollups"]})
                    await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=operation_id,
                        diagnostics_id=diagnostics_id, source_detail="recognition policy compensation",
                        rows_imported=0, rows_skipped=0, request_scope=request_scope)
        if row is None:
            raise RuntimeError("compute job insert returned no row")
        return ComputeJobResponse(**_compute_job_summary(row).model_dump())

    async def get_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:

        conn = await self._pool.acquire()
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
                        request_scope,
                        source_detail,
                        rows_imported,
                        rows_skipped,
                        attempts,
                        output_revision,
                        progress_stage,
                        progress_current,
                        progress_total,
                        progress_updated_at,
                        cancel_requested_at,
                        cancelled_at,
                        started_at,
                        heartbeat_at,
                        finished_at,
                        status,
                        job.created_at,
                        (select mutation.user_id from business_mutations mutation
                         where mutation.audit_id=job.audit_id) as owner_user_id
                    from business_compute_jobs job
                    where job.job_id = %s
                    """,
                    (str(job_id or "").strip(),),
                )
                row = await cur.fetchone()
        if row is None:
            raise ComputeJobNotFound(str(job_id))
        summary = _compute_job_summary(row)
        owns_job = str(row.get("owner_user_id") or "") == str(user.user_id)
        if not owns_job and not _user_can_observe_compute_job(
            tuple(summary.project_ids),
            user,
            owner_user_id=str(row.get("owner_user_id") or ""),
        ):
            raise ComputeJobNotFound(str(job_id))
        return ComputeJobResponse(**_visible_compute_job_summary(row, user).model_dump())

    async def cancel_compute_job(
        self,
        job_id: str,
        *,
        user: UserContext,
    ) -> ComputeJobResponse:
        clean_job_id = str(job_id or "").strip()
        conn = await self._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    select job.*, mutation.user_id as owner_user_id
                    from business_compute_jobs job
                    join business_mutations mutation on mutation.audit_id=job.audit_id
                    where job.job_id=%s
                    for update of job
                    """,
                    (clean_job_id,),
                )
                row = await cur.fetchone()
                if row is None:
                    raise ComputeJobNotFound(clean_job_id)
                current = dict(row)
                project_ids = current.get("project_ids") or []
                if isinstance(project_ids, str):
                    project_ids = json.loads(project_ids or "[]")
                clean_projects = tuple(str(item) for item in project_ids if str(item).strip())
                if not _user_can_cancel_compute_job(
                    clean_projects,
                    user,
                    owner_user_id=str(current.get("owner_user_id") or ""),
                ):
                    raise ComputeJobNotFound(clean_job_id)
                status = str(current.get("status") or "")
                if status == "cancelled":
                    return ComputeJobResponse(**_compute_job_summary(current).model_dump())
                if status not in {"queued", "failed", "leased", "running"}:
                    raise MutationRejected(
                        409,
                        "compute_job_not_cancellable",
                        "compute job is already terminal",
                    )
                if status in {"queued", "failed"}:
                    await cur.execute(
                        """
                        update business_compute_jobs
                        set status='cancelled',cancel_requested_at=coalesce(cancel_requested_at,now()),
                            cancel_requested_by=%s,cancelled_at=now(),finished_at=now(),
                            progress_stage='cancelled',progress_updated_at=now(),
                            lease_owner=null,lease_token=null,lease_expires_at=null,
                            heartbeat_at=now(),last_error=null
                        where job_id=%s and status in ('queued','failed')
                        returning *
                        """,
                        (user.user_id, clean_job_id),
                    )
                else:
                    await cur.execute(
                        """
                        update business_compute_jobs
                        set cancel_requested_at=coalesce(cancel_requested_at,now()),
                            cancel_requested_by=%s,progress_updated_at=now()
                        where job_id=%s and status in ('leased','running')
                        returning *
                        """,
                        (user.user_id, clean_job_id),
                    )
                updated = await cur.fetchone()
            await conn.commit()
        if updated is None:
            raise MutationRejected(
                409,
                "compute_job_state_changed",
                "compute job state changed before cancellation",
            )
        return ComputeJobResponse(**_compute_job_summary(updated).model_dump())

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

        conn = await self._pool.acquire()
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
                        request_scope,
                        source_detail,
                        rows_imported,
                        rows_skipped,
                        attempts,
                        output_revision,
                        progress_stage,
                        progress_current,
                        progress_total,
                        progress_updated_at,
                        cancel_requested_at,
                        cancelled_at,
                        started_at,
                        heartbeat_at,
                        finished_at,
                        status,
                        job.created_at,
                        (select mutation.user_id from business_mutations mutation
                         where mutation.audit_id=job.audit_id) as owner_user_id
                    from business_compute_jobs job
                    order by job.created_at desc, job.job_id desc
                    """
                )
                rows = await cur.fetchall()
        items = [
            _visible_compute_job_summary(row, user)
            for row in rows
            if str(row.get("owner_user_id") or "") == str(user.user_id) or _user_can_observe_compute_job(
                tuple(_compute_job_summary(row).project_ids),
                user,
                owner_user_id=str(row.get("owner_user_id") or ""),
            )
        ]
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
        conn = await self._pool.acquire()
        async with conn:
            return await run_compute_projection_jobs(
                conn,
                max_jobs=bounded_limit,
                worker_id=f"api-worker-{uuid.uuid4().hex}",
                control=PostgresJobRuntimeControl(self._pool),
                target_job_ids=target_job_ids,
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
        conn = await self._pool.acquire()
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

        conn = await self._pool.acquire()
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
        conn = await self._pool.acquire()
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


def _visible_compute_job_summary(row, user) -> ComputeJobSummary:
    """A creator can finish observing its job without receiving foreign scope."""
    from .permissions import ADMIN_ROLES

    summary = _compute_job_summary(row)
    if (str(user.role or "").strip() not in ADMIN_ROLES
        and str(row.get("owner_user_id") or "") == str(user.user_id)):
        visible = set(user.project_ids)
        summary.project_ids = [project for project in summary.project_ids if project in visible]
        if summary.invalidation:
            summary.invalidation = {**summary.invalidation, "project_ids": [
                project for project in summary.invalidation.get("project_ids", []) if project in visible]}
    return summary


def _compute_job_summary(row) -> ComputeJobSummary:
    request_scope = row.get("request_scope") or {}
    dependency_global = request_scope.get("dependency_global") if isinstance(request_scope, dict) else None
    invalidation = {}
    if row.get("source_batch_id"):
        dependency_global = True
    if type(dependency_global) is bool:
        invalidation = {"global": dependency_global,
                        "project_ids": [str(item) for item in (row.get("project_ids") or []) if item]}
    return ComputeJobSummary(
        job_id=str(row["job_id"] or ""),
        audit_id=str(row["audit_id"] or ""),
        operation_id=str(row["operation_id"] or ""),
        diagnostics_id=str(row["diagnostics_id"] or ""),
        job_type=str(row["job_type"] or ""),
        status=str(row["status"] or "queued"),  # type: ignore[arg-type]
        cache_scopes=[str(item) for item in (row["cache_scopes"] or []) if str(item or "").strip()],
        project_ids=[str(item) for item in (row["project_ids"] or []) if str(item or "").strip()],
        invalidation=invalidation,
        source_key=str(row["source_key"] or ""),
        source_batch_id=str(row["source_batch_id"] or ""),
        source_detail=str(row["source_detail"] or ""),
        rows_imported=int(row["rows_imported"] or 0),
        rows_skipped=int(row["rows_skipped"] or 0),
        attempts=int(row.get("attempts") or 0),
        output_revision=(
            int(row["output_revision"]) if row.get("output_revision") is not None else None
        ),
        progress_stage=str(row.get("progress_stage") or "queued"),
        progress_current=max(0, int(row.get("progress_current") or 0)),
        progress_total=max(1, int(row.get("progress_total") or 1)),
        progress_updated_at=str(row.get("progress_updated_at") or ""),
        cancel_requested_at=str(row.get("cancel_requested_at") or ""),
        cancelled_at=str(row.get("cancelled_at") or ""),
        started_at=str(row.get("started_at") or ""),
        heartbeat_at=str(row.get("heartbeat_at") or ""),
        finished_at=str(row.get("finished_at") or ""),
        created_at=str(row["created_at"] or ""),
    )

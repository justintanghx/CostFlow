"""Server-authoritative application of persisted AI cost-analysis rows."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any

from costflow.schema import record_id_for_key
from costflow.services.ai_cost_analysis import apply_ai_cost_split
from costflow.split_engine import SplitEngine, SplitRow

from .change_events import canonical_content_hash
from .flow_leaf_projection import _cost_code_index, _project_index, _record_from_source
from .flow_projection_jobs import rebuild_flow_projection
from .job_control import checkpoint_job

APPLY_AI_COST_ANALYSIS_JOB_TYPE = "apply_ai_cost_analysis"
ORG_ID = "local"


class ApplyAiCostAnalysisRequestError(ValueError):
    """Raised when the job payload is not the exact server-reference contract."""


@dataclass(frozen=True)
class ApplyAiCostAnalysisResult:
    output_revision: int
    row_count: int
    analysis_revision: int
    event_sequences: tuple[int, ...]


def validate_apply_ai_request_payload(payload: object) -> tuple[str, int]:
    """Accept only an analysis identity and its optimistic revision guard."""
    if not isinstance(payload, dict) or set(payload) != {
        "analysis_id",
        "expected_analysis_revision",
    }:
        raise ApplyAiCostAnalysisRequestError(
            "apply_ai_cost_analysis payload must contain only analysis_id and "
            "expected_analysis_revision"
        )
    analysis_id = str(payload.get("analysis_id") or "").strip()
    expected_revision = payload.get("expected_analysis_revision")
    if not analysis_id:
        raise ApplyAiCostAnalysisRequestError("analysis_id is required")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        raise ApplyAiCostAnalysisRequestError("expected_analysis_revision must be an integer")
    if expected_revision < 1:
        raise ApplyAiCostAnalysisRequestError("expected_analysis_revision must be positive")
    return analysis_id, expected_revision


def build_ai_split_rows(
    *,
    analysis_record_id: int,
    analysis_rows: list[dict[str, Any]],
    source: dict[str, Any],
    project_index: Any,
    cost_code_index: Any,
) -> list[SplitRow]:
    """Build the same L0/L1/L3 authoritative tree as the established desktop path."""
    record = _record_from_source(source)
    if int(record.record_id) != int(analysis_record_id):
        raise RuntimeError("AI analysis record_id does not match its source record_key")
    engine = SplitEngine(project_index, cost_code_index)
    result = apply_ai_cost_split(
        engine,
        int(analysis_record_id),
        analysis_rows,
        record=record,
    )
    if not bool(result.get("ok")):
        raise RuntimeError(str(result.get("reason") or "AI analysis has no applicable rows"))
    return list(engine.rows_by_record.get(int(analysis_record_id), ()))


def affected_ai_project_scopes(
    resolved_project_ids: set[str],
    analysis_project_id: str,
) -> tuple[str, ...]:
    """Return one durable event scope per affected project, or org as fallback."""
    scopes = tuple(
        sorted(
            {
                _text(project_id)
                for project_id in (*resolved_project_ids, analysis_project_id)
                if _text(project_id)
            }
        )
    )
    return scopes or ("__org__",)


async def apply_ai_cost_analysis(cur: Any, job: dict[str, Any]) -> ApplyAiCostAnalysisResult:
    """Lock, revision-check and atomically apply one server-side AI analysis."""
    job_id = _text(job.get("job_id"))
    await checkpoint_job(job, stage="apply_ai_analysis", current=0, total=3)
    await cur.execute(
        """select output_revision,row_count,analysis_revision,event_sequences
        from business_ai_analysis_apply_outputs where job_id=%s""",
        (job_id,),
    )
    existing_output = await cur.fetchone()
    if existing_output is not None:
        return _result_from_manifest(dict(existing_output))

    try:
        analysis_id, expected_revision = validate_apply_ai_request_payload(
            _json_object(job.get("request_payload"))
        )
    except ApplyAiCostAnalysisRequestError as exc:
        raise RuntimeError(str(exc)) from exc
    project_ids = _string_list(job.get("project_ids"))
    if not project_ids:
        raise RuntimeError("apply_ai_cost_analysis requires an authorized project scope")

    from .dependency_scopes import lock_projection_scope
    from .recovery_inputs import advance_input_revision

    guard = await lock_projection_scope(cur, job)
    if not guard.scope.global_write or guard.scope.org_id != ORG_ID:
        raise RuntimeError("AI analysis apply requires an organization-wide dependency fence")

    await cur.execute(
        """select * from ai_cost_analysis
        where org_id=%s and id=%s and coalesce(is_deleted,0)=0 for update""",
        (ORG_ID, analysis_id),
    )
    analysis = dict(await cur.fetchone() or {})
    if not analysis:
        raise RuntimeError("AI cost analysis no longer exists")
    current_revision = int(analysis.get("revision") or 0)
    if current_revision != expected_revision:
        raise RuntimeError(
            f"AI cost analysis revision is stale; expected {expected_revision}, "
            f"current {current_revision}"
        )
    if _text(analysis.get("status")) != "pending":
        raise RuntimeError("AI cost analysis is not pending")
    analysis_project_id = _text(analysis.get("project_id"))
    global_access = "__all__" in project_ids
    if analysis_project_id and not global_access and analysis_project_id not in project_ids:
        raise RuntimeError("AI cost analysis project is outside the authorized job scope")

    record_id = int(analysis.get("record_id") or 0)
    if record_id <= 0:
        raise RuntimeError("AI cost analysis requires a positive record_id")
    source = await _source_for_record_id(cur, record_id=record_id)
    analysis_rows = _analysis_rows(analysis.get("rows_json"))
    project_index = await _project_index(cur)
    cost_code_index = await _cost_code_index(cur)
    split_rows = await asyncio.to_thread(
        build_ai_split_rows,
        analysis_record_id=record_id,
        analysis_rows=analysis_rows,
        source=source,
        project_index=project_index,
        cost_code_index=cost_code_index,
    )
    await checkpoint_job(job, stage="apply_ai_analysis", current=1, total=3)
    resolved_project_ids = {
        _text(row.recognized_project_id) for row in split_rows if _text(row.recognized_project_id)
    }
    unauthorized_projects = resolved_project_ids.difference(project_ids)
    if unauthorized_projects and not global_access:
        raise RuntimeError("AI split rows resolve outside the authorized job project scope")

    await _replace_split_rows(
        cur,
        record_id=record_id,
        record_key=_text(source.get("record_key")),
        rows=split_rows,
    )
    await advance_input_revision(cur, guard.scope)
    source_key = _text(source.get("source_key"))
    projection = await rebuild_flow_projection(
        cur,
        {
            **job,
            "source_key": source_key,
            "source_batch_id": _text(source.get("source_batch_id")),
        },
    )
    await checkpoint_job(job, stage="apply_ai_analysis", current=2, total=3)

    await cur.execute(
        """update ai_cost_analysis
        set status='applied',updated_at=extract(epoch from now())::text,
            revision=revision+1,content_hash=%s
        where org_id=%s and id=%s and revision=%s and status='pending'
        returning revision""",
        (
            canonical_content_hash(
                {
                    "analysis_id": analysis_id,
                    "record_id": record_id,
                    "rows": [_split_row_snapshot(row) for row in split_rows],
                }
            ),
            ORG_ID,
            analysis_id,
            expected_revision,
        ),
    )
    updated = await cur.fetchone()
    if updated is None:
        raise RuntimeError("AI cost analysis revision changed before apply")
    analysis_revision = int(updated.get("revision") or 0)

    authoritative = {
        "analysis_id": analysis_id,
        "record_id": record_id,
        "project_id": analysis_project_id,
        "status": "applied",
        "revision": analysis_revision,
        "split_row_count": len(split_rows),
        "output_revision": projection.output_revision,
        "source_key": source_key,
    }
    content_hash = canonical_content_hash(authoritative)
    event_scopes = affected_ai_project_scopes(resolved_project_ids, analysis_project_id)
    affected_project_ids = tuple(scope for scope in event_scopes if scope != "__org__")
    event_sequences = tuple(
        [
            await _append_change_event(
                cur,
                job=job,
                analysis_id=analysis_id,
                analysis_revision=analysis_revision,
                scope_key=scope_key,
                authoritative={**authoritative, "affected_project_ids": list(affected_project_ids)},
            )
            for scope_key in event_scopes
        ]
    )
    from psycopg.types.json import Jsonb

    await cur.execute(
        """insert into business_ai_analysis_apply_outputs(
          job_id,analysis_id,analysis_revision,record_id,output_revision,row_count,
          event_sequences,content_hash,created_at
        ) values(%s,%s,%s,%s,%s,%s,%s,%s,now())""",
        (
            job_id,
            analysis_id,
            analysis_revision,
            record_id,
            projection.output_revision,
            len(split_rows),
            Jsonb(list(event_sequences)),
            content_hash,
        ),
    )
    return ApplyAiCostAnalysisResult(
        output_revision=projection.output_revision,
        row_count=len(split_rows),
        analysis_revision=analysis_revision,
        event_sequences=event_sequences,
    )


async def _source_for_record_id(cur: Any, *, record_id: int) -> dict[str, Any]:
    await cur.execute(
        """select * from source_transactions
        where org_id=%s and coalesce(is_deleted,0)=0 and source_record_id=%s
        order by source_key,record_key""",
        (ORG_ID, str(record_id)),
    )
    exact = [dict(row) for row in await cur.fetchall()]
    for source in exact:
        if record_id_for_key(_text(source.get("record_key"))) == record_id:
            return source
    await cur.execute(
        """select * from source_transactions
        where org_id=%s and coalesce(is_deleted,0)=0 and coalesce(source_record_id,'')=''
        order by source_key,record_key""",
        (ORG_ID,),
    )
    for raw in await cur.fetchall():
        source = dict(raw)
        if record_id_for_key(_text(source.get("record_key"))) == record_id:
            return source
    raise RuntimeError("AI cost analysis source transaction no longer exists")


async def _replace_split_rows(
    cur: Any,
    *,
    record_id: int,
    record_key: str,
    rows: list[SplitRow],
) -> None:
    await cur.execute(
        """update split_rows set is_deleted=1,deleted_at=now(),
          updated_at=extract(epoch from now()),revision=revision+1
        where org_id=%s and record_id=%s and coalesce(is_deleted,0)=0""",
        (ORG_ID, record_id),
    )
    for row in rows:
        await cur.execute(
            """insert into split_rows(
              row_id,record_id,record_key,parent_row_id,level,sort_order,project_name,
              cost_code,split_amount,split_basis,warning_flags,is_user_modified,updated_at,
              recognized_project_id,recognized_project_state,recognized_project_name,
              recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,
              org_id,revision,is_deleted,deleted_at
            ) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,extract(epoch from now()),
                     %s,%s,%s,%s,%s,%s,%s,1,0,null)
            on conflict(org_id,row_id) do update set
              record_id=excluded.record_id,record_key=excluded.record_key,
              parent_row_id=excluded.parent_row_id,level=excluded.level,
              sort_order=excluded.sort_order,project_name=excluded.project_name,
              cost_code=excluded.cost_code,split_amount=excluded.split_amount,
              split_basis=excluded.split_basis,warning_flags=excluded.warning_flags,
              is_user_modified=1,updated_at=extract(epoch from now()),
              recognized_project_id=excluded.recognized_project_id,
              recognized_project_state=excluded.recognized_project_state,
              recognized_project_name=excluded.recognized_project_name,
              recognized_cost_code=excluded.recognized_cost_code,
              recognized_cost_code_state=excluded.recognized_cost_code_state,
              recognized_cost_code_desc=excluded.recognized_cost_code_desc,
              revision=split_rows.revision+1,is_deleted=0,deleted_at=null""",
            (
                row.row_id,
                record_id,
                record_key,
                row.parent_row_id,
                row.level,
                row.sort_order,
                row.project_name,
                row.cost_code,
                row.split_amount,
                row.split_basis,
                json.dumps(row.warning_flags, ensure_ascii=False, separators=(",", ":")),
                row.recognized_project_id,
                row.recognized_project_state,
                row.recognized_project_name,
                row.recognized_cost_code,
                row.recognized_cost_code_state,
                row.recognized_cost_code_desc,
                ORG_ID,
            ),
        )


async def _append_change_event(
    cur: Any,
    *,
    job: dict[str, Any],
    analysis_id: str,
    analysis_revision: int,
    scope_key: str,
    authoritative: dict[str, Any],
) -> int:
    from psycopg.types.json import Jsonb

    await cur.execute(
        "select user_id from business_mutations where audit_id=%s",
        (_text(job.get("audit_id")),),
    )
    mutation = dict(await cur.fetchone() or {})
    actor_id = _text(mutation.get("user_id")) or "system"
    await cur.execute(
        """insert into business_change_events(
          event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,operation,
          entity_type,entity_id,field_key,revision_scope,revision,actor_id,
          actor_display_name,authoritative_result,content_hash,is_deleted
        ) values(%s,%s,%s,%s,%s,%s,'apply','ai_cost_analysis',%s,'','row',%s,
                 %s,%s,%s,%s,false)
        returning event_sequence""",
        (
            uuid.uuid4().hex,
            ORG_ID,
            scope_key,
            _text(job.get("audit_id")),
            _text(job.get("operation_id")),
            _text(job.get("diagnostics_id")),
            analysis_id,
            analysis_revision,
            actor_id,
            actor_id,
            Jsonb(authoritative),
            canonical_content_hash(authoritative),
        ),
    )
    event = await cur.fetchone()
    event_sequence = int((event or {}).get("event_sequence") or 0)
    if event_sequence <= 0:
        raise RuntimeError("AI analysis apply did not persist a change event")
    await cur.execute("select pg_notify('costflow_business_events', %s)", (str(event_sequence),))
    return event_sequence


def _split_row_snapshot(row: SplitRow) -> dict[str, Any]:
    return {
        "row_id": row.row_id,
        "parent_row_id": row.parent_row_id,
        "level": row.level,
        "sort_order": row.sort_order,
        "project_name": row.project_name,
        "cost_code": row.cost_code,
        "split_amount": row.split_amount,
        "recognized_project_id": row.recognized_project_id,
        "recognized_cost_code": row.recognized_cost_code,
    }


def _result_from_manifest(row: dict[str, Any]) -> ApplyAiCostAnalysisResult:
    return ApplyAiCostAnalysisResult(
        output_revision=int(row.get("output_revision") or 0),
        row_count=int(row.get("row_count") or 0),
        analysis_revision=int(row.get("analysis_revision") or 0),
        event_sequences=tuple(int(item) for item in _json_list(row.get("event_sequences"))),
    )


def _analysis_rows(value: Any) -> list[dict[str, Any]]:
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value or "[]")
        except json.JSONDecodeError as exc:
            raise RuntimeError("AI cost analysis rows_json is invalid JSON") from exc
    if not isinstance(parsed, list):
        raise RuntimeError("AI cost analysis rows_json must be a list")
    return [dict(row) for row in parsed if isinstance(row, dict)]


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _string_list(value: Any) -> tuple[str, ...]:
    parsed = value
    if isinstance(value, str):
        try:
            parsed = json.loads(value or "[]")
        except json.JSONDecodeError:
            parsed = []
    if not isinstance(parsed, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(_text(item) for item in parsed if _text(item)))


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value or "[]")
        except json.JSONDecodeError:
            return []
        return list(parsed) if isinstance(parsed, list) else []
    return []


def _text(value: Any) -> str:
    return str(value or "").strip()

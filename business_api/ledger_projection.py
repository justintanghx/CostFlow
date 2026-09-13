"""Ledger annotations and off-process details for the shared subject scope."""

from __future__ import annotations

import hashlib
import json

from costflow.services.off_process_cost import build_off_process_synthetics

from .read_models import ReadModelUnavailable


def comparison_content_hash(rows):
    fields = ("row_kind", "row_id", "status", "ledger_amount", "flow_amount", "line_refs", "project_names", "reason")
    values = [{key: row.get(key) for key in fields} for row in rows]
    for row in values:
        row["line_refs"] = sorted(row.get("line_refs") or (), key=lambda item: item["line_id"])
    values.sort(key=lambda row: (row["row_kind"], row["row_id"]))
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


async def comparison_published_or_pending(cur, *, org_id, project_id, content_hash):
    from .dependency_scopes import _GLOBAL_SCOPE_REASONS
    from .project_analysis_outputs import SCHEMA_VERSION, _validated_manifest

    await cur.execute("select schema_version,manifest from business_project_analysis_heads where org_id=%s and project_id=%s",
                      (org_id, project_id))
    head = await cur.fetchone()
    if head and head["schema_version"] == SCHEMA_VERSION:
        try:
            if _validated_manifest(head["manifest"]).get("ledger_comparison_hash") == content_hash:
                return True
        except ReadModelUnavailable:
            pass  # A failed or old publication needs another background job.
    await cur.execute(
        """select 1 from business_compute_jobs job
        where job.job_type='recalculate_project_rollups'
          and coalesce(job.request_scope->>'org_id','local')=%s
          and job.cancel_requested_at is null
          and ((job.status in ('queued','failed') and job.attempts<job.max_attempts)
            or (job.status in ('leased','running') and job.lease_expires_at>now()
                and job.attempts<job.max_attempts))
          and (case when job.request_scope ? 'scope_version' then
            job.request_scope->'scope_version'='2'::jsonb
            and job.project_ids=job.request_scope->'write_project_ids'
            and ((job.request_scope->>'scope_kind'='global'
                  and job.request_scope->>'global_reason'=any(%s::text[]))
              or (job.request_scope->>'scope_kind' in ('records','projects')
                  and coalesce(job.request_scope->'global_reason','null'::jsonb)='null'::jsonb
                  and job.project_ids @> %s::jsonb))
            else (job.project_ids @> %s::jsonb
              or (job.project_ids='[]'::jsonb and not job.request_scope ? 'source_records')) end)
          and not exists(select 1 from business_compute_jobs dependency
            where dependency.operation_id=job.operation_id
              and (dependency.status in ('dead','cancelled') or dependency.cancel_requested_at is not null))
        limit 1""", (org_id, sorted(_GLOBAL_SCOPE_REASONS), json.dumps([project_id]), json.dumps([project_id])),
    )
    return await cur.fetchone() is not None


async def store_comparisons(cur, *, org_id, project_id, revision, rows):
    """Persist actual annotation differences; publication seals bind freshness.

    An unchanged row retains the ledger revision that last changed its body.
    Current readiness is verified with the publication's comparison input hash.
    """
    from psycopg.types.json import Jsonb

    incoming = [{**row, **{key: str(row[key]) if row[key] is not None else None
                           for key in ("ledger_amount", "flow_amount")}} for row in rows]
    identities = {(row["row_kind"], row["row_id"]) for row in incoming}
    if len(identities) != len(incoming):
        raise ValueError("ledger comparison identities must be unique")
    await cur.execute(
        """with incoming as materialized (
            select * from jsonb_to_recordset(%s::jsonb) as item(
                row_kind text,row_id text,status text,ledger_amount numeric,flow_amount numeric,
                line_refs jsonb,project_names jsonb,reason text)
        ), retired as (
            update business_financial_ledger_comparisons stored set is_deleted=1
            where stored.org_id=%s and stored.project_id=%s and stored.is_deleted=0
              and not exists(select 1 from incoming where incoming.row_kind=stored.row_kind and incoming.row_id=stored.row_id)
            returning stored.row_kind,stored.row_id
        ), changed as (
            insert into business_financial_ledger_comparisons as stored(
            org_id,project_id,row_kind,row_id,ledger_revision,status,ledger_amount,flow_amount,
            line_refs,project_names,reason,is_deleted)
            select %s,%s,row_kind,row_id,%s,status,ledger_amount,flow_amount,line_refs,project_names,reason,0
            from incoming order by row_kind,row_id
            on conflict(org_id,project_id,row_kind,row_id) do update set
              ledger_revision=excluded.ledger_revision,status=excluded.status,
              ledger_amount=excluded.ledger_amount,flow_amount=excluded.flow_amount,
              line_refs=excluded.line_refs,project_names=excluded.project_names,
              reason=excluded.reason,is_deleted=0
            where (stored.status,stored.ledger_amount::text,stored.flow_amount::text,
                   stored.line_refs,stored.project_names,stored.reason,stored.is_deleted)
              is distinct from (excluded.status,excluded.ledger_amount::text,excluded.flow_amount::text,
                                excluded.line_refs,excluded.project_names,excluded.reason,0)
            returning row_kind,row_id
        ) select 'delete' as action,row_kind,row_id from retired
          union all select 'upsert' as action,row_kind,row_id from changed""",
        (Jsonb(incoming), org_id, project_id, org_id, project_id, revision))
    return [dict(row) for row in await cur.fetchall()]


def load_ledger_details(fetchall, *, org_id, project_ids, limit):
    comparisons = fetchall(
        """select row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason
        from business_financial_ledger_comparisons
        where org_id=%s and project_id=any(%s) and is_deleted=0
        order by project_id,row_kind,row_id limit %s""",
        (org_id, list(project_ids), limit + 1),
    )
    costs = fetchall(
        """select cost.*,coalesce((select business.revision from business_revisions business
          where business.entity_key='off_process_cost:' || cost.id),cost.revision) as authority_revision
        from cloud_off_process_cost cost
        where cost.org_id=%s and cost.project_id=any(%s) and coalesce(cost.is_deleted,0)=0
        order by cost.project_id,cost.id limit %s""",
        (org_id, list(project_ids), limit + 1),
    )
    if len(comparisons) > limit or len(costs) > limit:
        raise ReadModelUnavailable("ledger detail exceeds the bounded analysis input")
    # PostgreSQL NUMERIC is Decimal. Keep exact currency text at the persisted
    # presentation boundary rather than leaking a Python-only value into JSONB.
    annotations = {(row["row_kind"], row["row_id"]): {
        **dict(row), **{key: str(row[key]) if row[key] is not None else None
                      for key in ("ledger_amount", "flow_amount")},
    } for row in comparisons}
    records, splits = build_off_process_synthetics(costs)
    by_record = {record.record_id: record for record in records}
    by_id = {row["id"]: dict(row) for row in costs}
    details = []
    for split in splits:
        record = by_record[split.record_id]
        cost_id = record.derived["off_process_id"]
        cost = by_id[cost_id]
        raw = cost.get("raw_json") or {}
        raw = json.loads(raw) if isinstance(raw, str) else raw
        details.append({
            "source_key": "off_process_cost", "record_key": record.record_key,
            "record_id": record.record_id, "row_id": split.row_id,
            "off_process_id": cost_id, "is_off_process": True,
            "parent_row_id": "", "level": 0, "sort_order": 0,
            "project_id": split.recognized_project_id,
            "recognized_project_id": split.recognized_project_id,
            "recognized_project_name": split.recognized_project_name,
            "recognized_project_state": "user", "project_name": split.project_name,
            "cost_code": split.cost_code, "recognized_cost_code": split.cost_code,
            "recognized_cost_code_state": "user", "flow_cost_code": "",
            "split_amount": cost["amount"], "flow_amount": cost["amount"],
            "include_in_dynamic": record.derived["include_in_dynamic"],
            "vendor_id": cost.get("vendor_id", ""), "vendor_name": cost.get("payee", ""),
            "payee": cost.get("payee", ""), "request_no": cost.get("pay_date", ""),
            "flow_details": record.effective.get("desc_details", ""),
            "row_revision": cost.get("authority_revision", cost["revision"]), "output_revision": cost["revision"],
            "contract_ids_json": json.dumps(raw.get("contract_ids") or []),
            "ledger_comparison": annotations.get(("off_process", cost_id), {}),
        })
    return details, annotations

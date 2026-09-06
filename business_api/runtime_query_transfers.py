"""Shared persisted transfer metadata for runtime queries outside project facts."""

import hashlib
import json
import uuid

from costflow.services.runtime_presentation import (
    PRESENTATION_CONTRACT_VERSION,
    VIEW_PRESENTATION_CONTRACTS,
)

from .read_models import ReadModelUnavailable
from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY

RUNTIME_TRANSFER_JOB = "publish_runtime_transfer"
TRANSFER_LOCK = 0x43465452
MAX_PENDING = 16
MAX_ENTRIES = 128
MAX_BYTES = 512 * 1024 * 1024
RUNTIME_VIEWS = frozenset(VIEW_PRESENTATION_CONTRACTS) | {
    "project_master", "vendor_master", "permissions", "permission_self", "flow_projection",
    "source_transactions", "source_metadata", "knowledge_base", "reconciliation_results",
    "ai_cost_analysis", "source_versions", "source_import_versions",
}
GENERATION_SQL = """
with params as (select %s::text as org_id,%s::text[] as scopes)
select coalesce((select max(latest.delivery_sequence) from params,
  unnest(params.scopes) selected(scope_key) cross join lateral (
    select event.delivery_sequence from business_change_events event
    where event.org_id=params.org_id and event.scope_key=selected.scope_key and event.delivery_sequence is not null
      and not (event.entity_type='compute_job' and event.field_key='publish_runtime_transfer')
      and event.entity_type not in ('user_column_preferences','edit_history','data_source_meta')
    order by event.delivery_sequence desc limit 1
  ) latest),0) as generation,
  exists(select 1 from business_change_events event,params
    where event.org_id=params.org_id and event.scope_key=any(params.scopes) and event.delivery_sequence is null
      and not (event.entity_type='compute_job' and event.field_key='publish_runtime_transfer')
      and event.entity_type not in ('user_column_preferences','edit_history','data_source_meta')) as pending
"""


class RuntimeTransferPending(ReadModelUnavailable):
    code = "runtime_transfer_pending"


def runtime_query(*, view_key, scope_key, user, cursor="", limit=1000, source_keys=(),
                  project_ids=(), event_scope_keys=()):
    if view_key not in RUNTIME_VIEWS:
        raise ValueError("unsupported runtime view")
    if str(cursor or "").strip() and view_key != "flow":
        raise ValueError("runtime snapshots are complete and do not accept a page cursor")
    query = dict(view_key=view_key, scope_key=scope_key, cursor=cursor, limit=int(limit),
                 source_keys=sorted(set(source_keys)), project_ids=sorted(set(project_ids)),
                 event_scope_keys=sorted(set(event_scope_keys)),
                 presentation_contract_version=PRESENTATION_CONTRACT_VERSION)
    # Personal permission pages are the only actor-specific business payloads.
    if view_key in {"permissions", "permission_self"}:
        query["user"] = dict(user_id=user.user_id, role=user.role, project_ids=list(user.project_ids))
    query["org_id"] = user.org_id
    key = hashlib.sha256(json.dumps(query, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return key, query


def read_runtime_query(fetchall, *, query_key, query, encoded=False, expected_hash=""):
    state = fetchall(GENERATION_SQL, (query["org_id"], query["event_scope_keys"]))[0]
    generation = int(state["generation"])
    if state["pending"]:
        return None, generation
    transfer = ",payload_gzip" if encoded else ""
    rows = fetchall(
        f"select manifest,content_hash{transfer} from business_runtime_query_transfers "
        "where org_id=%s and query_key=%s and generation=%s",
        (query["org_id"], query_key, generation),
    )
    if not rows:
        return None, generation
    row = rows[0]
    payload, digest = row["manifest"], row["content_hash"]
    if expected_hash and expected_hash != digest:
        raise ReadModelUnavailable("desktop transfer generation changed; retry")
    if not isinstance(payload, dict) or not isinstance(digest, str) or len(digest) != 64:
        raise ReadModelUnavailable("desktop transfer manifest is malformed")
    if encoded:
        if not isinstance(row["payload_gzip"], bytes) or not row["payload_gzip"]:
            raise ReadModelUnavailable("desktop transfer bytes are unavailable")
        payload = {**payload, PAYLOAD_GZIP_KEY: row["payload_gzip"]}
    return (payload, digest, str(payload["projection_revision"]), str(payload["generated_at"])), generation


def queue_runtime_query(conn, *, query_key, query):
    """Register at most one bounded transfer job per exact shared query.

    The caller commits this cache-only registration before returning pending.
    A transaction lock serializes admission; each subsequent statement gets a
    fresh READ COMMITTED snapshot after the lock, including competing requests.
    """
    from psycopg.types.json import Jsonb

    with conn.transaction(), conn.cursor() as cur:
        cur.execute("select pg_advisory_xact_lock(%s)", (TRANSFER_LOCK,))
        cur.execute(GENERATION_SQL, (query["org_id"], query["event_scope_keys"]))
        state = cur.fetchone()
        generation = int(state["generation"])
        if state["pending"]:
            return "pending"
        cur.execute("select 1 from business_runtime_query_transfers where org_id=%s and query_key=%s and generation=%s",
                    (query["org_id"], query_key, generation))
        if cur.fetchone():
            return "ready"
        scope = {"query_key": query_key, "generation": generation, "org_id": query["org_id"]}
        cur.execute("select status from business_compute_jobs where job_type=%s and request_scope @> %s "
                    "and status in ('queued','failed','leased','running') order by created_at desc limit 1",
                    (RUNTIME_TRANSFER_JOB, Jsonb(scope)))
        existing = cur.fetchone()
        if existing:
            return "pending"
        cur.execute("select count(*) as count from business_compute_jobs where job_type=%s "
                    "and status in ('queued','failed','leased','running')", (RUNTIME_TRANSFER_JOB,))
        if int(cur.fetchone()["count"]) >= MAX_PENDING:
            return "busy"
        job_id = uuid.uuid4().hex
        projects = query["project_ids"] or ([query["scope_key"]] if query["scope_key"] != "__org__" else [])
        cur.execute(
            "insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,"
            "operation,entity_type,entity_id,base_revision,revision,payload,impact) "
            "values(%s,%s,%s,'system:runtime-transfer',%s,'publish','runtime_transfer',%s,0,0,%s,'{}'::jsonb)",
            (job_id, job_id, job_id, "runtime-transfer:" + query_key, query_key, Jsonb(scope)),
        )
        cur.execute(
            "insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,job_type,"
            "cache_scopes,project_ids,status,request_scope,request_payload) "
            "values(%s,%s,%s,%s,%s,%s,%s,'queued',%s,%s)",
            (job_id, job_id, job_id, job_id, RUNTIME_TRANSFER_JOB, Jsonb(["global"]), Jsonb(projects),
             Jsonb(scope), Jsonb(query)),
        )
    return "pending"


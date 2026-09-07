"""Publish bounded desktop transfers in the existing compute worker."""
import asyncio
from dataclasses import dataclass

from costflow.services.cloud_runtime import canonical_snapshot_content_hash

from .read_models import ReadModelUnavailable
from .runtime_query_transfers import GENERATION_SQL, MAX_BYTES, MAX_ENTRIES
from .runtime_snapshot_cache import RuntimeSnapshotCache
from .runtime_snapshot_transfer import encode_published_payload

BUILD_LOCK = 0x43465442


@dataclass(frozen=True)
class RuntimeTransferResult:
    output_revision: int
    byte_count: int


async def publish_runtime_query(cur, job):
    from psycopg.types.json import Jsonb

    from .models import UserContext
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader
    from .runtime_snapshot_builder import (
        _compact_runtime_payload,
        _runtime_complete_snapshot_payload,
    )

    query = job["request_payload"]
    scope = job["request_scope"]
    org_id, query_key = query["org_id"], scope["query_key"]
    await cur.execute("select pg_advisory_xact_lock(%s)", (BUILD_LOCK,))
    await cur.execute(GENERATION_SQL, (org_id, query["event_scope_keys"]))
    state = await cur.fetchone()
    generation = int(state["generation"])
    if state["pending"]:
        raise ReadModelUnavailable("desktop input notifications are awaiting delivery")
    await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall,
                                  query_runner_trust_jsonb=True).require_runtime_project_inputs(query))
    await cur.execute("select byte_count from business_runtime_query_transfers where org_id=%s and query_key=%s and generation=%s",
                      (org_id, query_key, generation))
    existing = await cur.fetchone()
    if existing:
        await cur.execute("update business_runtime_query_transfers set job_id=%s where org_id=%s and query_key=%s",
                          (job["job_id"], org_id, query_key))
        return RuntimeTransferResult(generation + 1, int(existing["byte_count"]))
    # A queued request is allowed to coalesce to the newest committed generation.
    # No source recognition or financial mutation is performed by this job.
    user = UserContext(org_id=org_id, **query.get("user", {"user_id": "runtime-publication", "role": "super_admin"}))

    def build(fetchall):
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
        arguments = {key: query[key] for key in ("view_key", "scope_key", "cursor", "limit",
                     "source_keys", "project_ids", "presentation_contract_version")}
        payload = asyncio.run(_runtime_complete_snapshot_payload(
            provider, user=user, preferences={}, event_sequence=generation, **arguments))
        if payload.get("state") not in {"ready", "verified_empty"}:
            raise ReadModelUnavailable("desktop transfer is awaiting complete authoritative inputs")
        payload = _compact_runtime_payload(query["view_key"], payload)
        revision = str(payload.get("projection_revision") or f"runtime:{generation}")
        payload["projection_revision"] = revision
        digest = canonical_snapshot_content_hash(payload)
        snapshot = (payload, digest, revision, str(payload.get("generated_at") or ""))
        return RuntimeSnapshotCache._manifest(snapshot)[0], digest, encode_published_payload(payload)

    manifest, digest, encoded = await _build_with_transaction_reader(cur, build)
    await cur.execute(GENERATION_SQL, (org_id, query["event_scope_keys"]))
    state = await cur.fetchone()
    if state["pending"] or int(state["generation"]) != generation:
        raise ReadModelUnavailable("desktop inputs changed during publication; retry")
    await cur.execute(
        "insert into business_runtime_query_transfers(org_id,query_key,generation,job_id,manifest,content_hash,payload_gzip,byte_count) "
        "values(%s,%s,%s,%s,%s,%s,%s,%s) on conflict(org_id,query_key) do update set "
        "generation=excluded.generation,job_id=excluded.job_id,manifest=excluded.manifest,"
        "content_hash=excluded.content_hash,payload_gzip=excluded.payload_gzip,byte_count=excluded.byte_count,"
        "published_at=clock_timestamp()",
        (org_id, query_key, generation, job["job_id"], Jsonb(manifest), digest, encoded, len(encoded)),
    )
    # Only replaceable transfer rows are retired. Business data and job receipts
    # retain their existing lifecycles. Keep the newest result even at capacity.
    await cur.execute(
        "with ranked as (select query_key,row_number() over(order by published_at desc,query_key) as n,"
        "sum(byte_count) over(order by published_at desc,query_key) as bytes "
        "from business_runtime_query_transfers where org_id=%s) "
        "delete from business_runtime_query_transfers transfer using ranked "
        "where transfer.org_id=%s and transfer.query_key=ranked.query_key and (ranked.n>%s or ranked.bytes>%s)",
        (org_id, org_id, MAX_ENTRIES, MAX_BYTES),
    )
    return RuntimeTransferResult(generation + 1, len(encoded))


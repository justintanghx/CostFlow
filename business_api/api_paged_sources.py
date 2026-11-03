"""Install complete mapped sources on the caller's existing organization fence.

Shared reconciliation, row writer, fingerprints, revisions and change events are
used once per source; page transactions never publish partial source state.
"""

import time
import uuid

from psycopg.types.json import Json, Jsonb

from .api_paged_preparation import PAGE_BYTES, PAGE_ROWS
from .api_source_staging import digest, encoded
from .impact import ImpactGraph
from .models import MutationDryRunRequest, SourceImportResponse
from .source_import_changes import source_content_root
from .source_refresh import ValidatedRefresh
from .source_row_writer import write_source_rows


async def admit_source(cur, stage, run, *, user):
    """Validate the real generation and establish its bounded commit context."""
    row, lease = await stage._load(cur, run, user=user, session_id=run["session_id"], active=True)
    source = lease.source_key
    head = await stage.refresh._head(cur, user.org_id, source)
    now = await stage.refresh._clock(cur)
    manifest = row["normalized_manifest"]
    lease.seal(
        head,
        artifact_hash=manifest["capture_hash"],
        artifact_bytes=len(encoded(row["manifest"])),
        manifest_hash=digest(manifest),
        now=now,
        user_id=user.user_id,
        session_id=lease.session_id,
    )
    context = ValidatedRefresh(head, lease, lease.hard_deadline)
    return row, context


async def install_source(cur, stage, run, candidate, *, user):
    from .postgres_repository import (
        _append_change_event,
        _persist_source_success,
        _source_success_values,
    )

    row, context = await admit_source(cur, stage, run, user=user)
    lease = context.lease
    source, run_id = lease.source_key, lease.run_id
    now = await stage.refresh._clock(cur)
    manifest = row["normalized_manifest"]
    detail = "lark.api.retained-source-compensation" if row.get("replay_origin") else "lark.api.full-table"
    entity_key = "source_rows:" + source
    await cur.execute(
        "insert into business_revisions(entity_key,revision) values(%s,0) on conflict do nothing",
        (entity_key,),
    )
    await cur.execute(
        "select revision from business_revisions where entity_key=%s for update", (entity_key,)
    )
    base = int((await cur.fetchone())["revision"])
    if base != lease.base_revision:
        raise ValueError("api_source_revision_changed")
    revision, count, changed, last = base + 1, 0, 0, ""
    batch_id, audit_id = str(uuid.uuid4()), str(uuid.uuid4())
    operation = "api:" + str(run_id)
    while True:
        await cur.execute(
            """with keys as (select mapped_key,resolved_bytes from business_api_identity_decisions
              where candidate_revision=%s and mapped_key>%s order by mapped_key limit %s),
              bounded as (select mapped_key,sum(resolved_bytes) over(order by mapped_key) as bytes from keys)
              select d.mapped_key,d.record_key,d.resolved_values,d.source_changed,d.source_fingerprint,
                not exists(select 1 from source_transactions s where s.source_key=%s and s.record_key=d.record_key) as new_source
              from business_api_identity_decisions d join bounded using(mapped_key)
              where d.candidate_revision=%s and bounded.bytes<=%s order by d.mapped_key""",
            (
                candidate["candidate_revision"],
                last,
                PAGE_ROWS,
                source,
                candidate["candidate_revision"],
                PAGE_BYTES,
            ),
        )
        page = await cur.fetchall()
        if not page:
            break
        keys = await write_source_rows(
            cur,
            [dict(item["resolved_values"]) for item in page if item["source_changed"]],
            source_key=source,
            source_batch_id=batch_id,
            next_revision=revision,
            current_ts=now,
            prefer_copy=True,
        )
        await cur.executemany(
            "insert into business_api_flow_ownership(org_id,source_key,record_key,api_created,source_fingerprint,origin_run_id,mapped_key) "
            "values('local',%s,%s,%s,%s,%s,%s) on conflict(org_id,source_key,record_key) do update "
            "set active=true,suspended_by=null,source_fingerprint=excluded.source_fingerprint,origin_run_id=excluded.origin_run_id,mapped_key=excluded.mapped_key",
            [(source, item["record_key"], item["new_source"], item["source_fingerprint"], run_id, item["mapped_key"]) for item in page],
        )
        # The source semantic fingerprint was produced by the retained hasher
        # during preparation and covered by the sealed identity digest. Bind it
        # to the just-installed physical xmin, without reloading whole bodies.
        await cur.execute(
            """insert into business_source_content_fingerprints
            (org_id,source_key,record_key,schema_version,content_hash,source_xmin)
            select s.org_id,s.source_key,s.record_key,'source.content.v1',d.source_fingerprint,s.xmin::text
            from source_transactions s join business_api_identity_decisions d on d.record_key=s.record_key
            where d.candidate_revision=%s and d.record_key=any(%s) and s.source_key=%s
            on conflict(org_id,source_key,record_key) do update
            set content_hash=excluded.content_hash,source_xmin=excluded.source_xmin""",
            (candidate["candidate_revision"], keys, source),
        )
        count += len(page)
        changed += len(keys)
        last = page[-1]["mapped_key"]
    if count != manifest["count"]:
        raise ValueError("api_source_page_count_changed")
    from .api_source_sets import flow_withdrawals

    withdrawals = await flow_withdrawals(
        cur, source=source, revision=candidate["candidate_revision"],
        replay_origin=row.get("replay_origin"), apply=True, batch_id=run_id,
    )
    if withdrawals != candidate["withdrawals"]:
        raise ValueError("api_compensation_source_set_changed")
    changed += withdrawals["count"]
    revision = revision if changed else base
    content_hash, row_count = await source_content_root(cur, org_id=user.org_id, source_key=source)
    await cur.execute(
        "update business_revisions set revision=%s,updated_at=now(),content_hash=%s "
        "where entity_key=%s",
        (revision, content_hash, entity_key),
    )
    await cur.execute(
        """insert into business_source_snapshot_manifests
        (source_key,revision,content_hash,row_count,source_batch_id,hash_schema,generated_at)
        values(%s,%s,%s,%s,%s,'source.content.root.v1',now()) on conflict(source_key) do update set
        revision=excluded.revision,content_hash=excluded.content_hash,row_count=excluded.row_count,
        source_batch_id=excluded.source_batch_id,hash_schema=excluded.hash_schema,generated_at=excluded.generated_at""",
        (source, revision, content_hash, row_count, batch_id),
    )
    meta, meta_revision = await _persist_source_success(
        cur, source_key=source, source_detail=detail, rows_imported=count
    )
    impact = ImpactGraph().resolve("import", "source_rows")
    response = SourceImportResponse(
        revision=revision,
        source_kind="source_rows",
        source_key=source,
        source_batch_id=batch_id,
        rows_imported=count,
        source_meta=meta,
        operation_id=operation,
        diagnostics_id=operation,
        impacted=impact,
        business_changed=bool(changed),
        receipt_status="applied" if changed else "audit_only",
    )
    descriptor = {
        "protocol": "api.paged.full.v1",
        "normalized_manifest": manifest,
        "candidate": candidate,
        "source_count": row_count,
        "withdrawals": withdrawals,
    }
    await cur.execute(
        """insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
        entity_key,client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
        base_revision,revision,payload,impact) values(%s,%s,%s,%s,%s,%s,%s,%s,'import','source_rows',%s,%s,%s,%s,%s)""",
        (
            audit_id,
            operation,
            operation,
            user.user_id,
            entity_key,
            operation,
            lease.session_id,
            lease.public()["commit_idempotency_key"],
            source,
            base,
            revision,
            Jsonb({"response": response.model_dump(mode="json"), "descriptor": descriptor}),
            Jsonb(impact.model_dump()),
        ),
    )
    await cur.execute(
        """insert into source_import_batches(source_batch_id,source_key,source_kind,source_detail,
        rows_imported,rows_skipped,imported_at,raw_json,business_changed,receipt_status)
        values(%s,%s,'source_rows',%s,%s,0,%s,%s,%s,%s)""",
        (
            batch_id,
            source,
            detail,
            count,
            time.time(),
            Jsonb({"run_id": str(run_id)}),
            bool(changed),
            response.receipt_status,
        ),
    )
    await cur.execute(
        """insert into cloud_source_import_versions(org_id,source_key,version_id,client_id,
        imported_at,affected_record_keys,rollback_payload_ref,created_at,updated_at,revision,is_deleted,raw_json)
        values('local',%s,%s,%s,now()::text,
        (select coalesce(json_agg(record_key order by record_key)::text,'[]') from business_api_identity_decisions
          where candidate_revision=%s),%s,now()::text,now()::text,1,0,'{}')""",
        (source, batch_id, operation, candidate["candidate_revision"], "api-run:" + str(run_id)),
    )
    await _append_change_event(
        cur,
        body=MutationDryRunRequest(
            operation="import",
            entity_type="source_rows",
            entity_id=source,
            base_revision=base,
            revision_scope="collection",
            actor_session_id=lease.session_id,
            client_mutation_id=operation,
            idempotency_key=lease.public()["commit_idempotency_key"],
            payload={"source_key": source, "source_batch_id": batch_id},
        ),
        user=user,
        audit_id=audit_id,
        operation_id=operation,
        diagnostics_id=operation,
        revision=revision,
        authoritative={
            "source_meta": _source_success_values(meta, meta_revision),
            "source_key": source,
            "source_batch_id": batch_id,
            "row_count": row_count,
            "content_hash": content_hash,
        },
        content_hash=content_hash,
    )
    # Compact protocol descriptor satisfies the retained run constraints; it is
    # deliberately not a SourceDeltaCommitRequest accepted by the old endpoint.
    await cur.execute(
        "update business_api_capture_runs set state='source_committed',prepared_request=%s,"
        "request_hash=%s,result=%s,updated_at=now() where run_id=%s",
        (Json(descriptor), digest(descriptor), Jsonb(response.model_dump(mode="json")), run_id),
    )
    return context, audit_id, batch_id, changed

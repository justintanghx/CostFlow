"""Short fenced installation of sealed, typed API calculation differences."""

import asyncio
import os

from psycopg import sql
from psycopg.errors import LockNotAvailable
from psycopg.types.json import Json, Jsonb

from .api_calculation_workspace import CONTROL, EMPTY, HOT, TABLES, _metadata, job_fence
from .api_candidate_recovery import claim_identity, owner_identity
from .api_leaf_preparation import input_fence
from .api_source_staging import ApiSourceStaging, digest
from .hot_read_snapshot import require_hot_promotion

FINAL_SECONDS = 5


class ApiCandidateStale(ValueError):
    """Retain the old publication and prepare again over current manual inputs."""


def _order(tables, metadata):
    result = []
    while len(result) < len(tables):
        ready = sorted(
            name
            for name in tables
            if name not in result
            and (
                set(metadata[name]["parents"])
                | (
                    {"source_transactions"}
                    if name
                    in {"business_source_content_fingerprints", "business_source_fingerprint_rows"}
                    else set()
                )
            )
            & set(tables)
            <= set(result)
        )
        if not ready:
            raise ValueError("api_candidate_foreign_key_cycle")
        result.extend(ready)
    return result


async def _install_table(cur, schema, table, meta, operation):
    target = sql.Identifier(schema, table)
    stage = sql.Identifier(
        "pg_temp", ("api_delta_" if operation == "upsert" else "api_delete_") + table
    )
    keys = meta["pk"]
    if operation == "delete":
        match = sql.SQL(" and ").join(
            sql.SQL("target.{}=value.{}").format(sql.Identifier(k), sql.Identifier(k)) for k in keys
        )
        await cur.execute(
            sql.SQL("delete from {} target using {} value where {}").format(target, stage, match)
        )
        return cur.rowcount
    count = 0
    if table == "cloud_project_budget_versions":
        await cur.execute(
            sql.SQL(
                "update {} target set is_current=0,updated_at=value.updated_at,revision=value.revision "
                "from {} value where target.org_id=value.org_id and target.project_id=value.project_id "
                "and target.version_id=value.version_id and target.is_current=1 and value.is_current=0"
            ).format(target, stage)
        )
        count = cur.rowcount
    columns = [
        c["attname"]
        for c in meta["columns"]
        if not c["attgenerated"]
        and not (table == "business_change_events" and c["attname"] == "event_sequence")
        and not (table == "source_transactions" and c["attname"] == "fingerprint_input_version")
    ]
    source_join = sql.SQL("")
    select = []
    for name in columns:
        if table == "business_source_content_fingerprints" and name == "source_xmin":
            select.append(sql.SQL("source.xmin::text"))
        elif table == "business_source_fingerprint_rows" and name == "input_binding":
            select.append(
                sql.SQL("source.fingerprint_input_version::text || '/' || value.row_fingerprint")
            )
        else:
            select.append(sql.Identifier("value", name))
    if table in {"business_source_content_fingerprints", "business_source_fingerprint_rows"}:
        source_join = sql.SQL(
            " join {}.source_transactions source on source.org_id=value.org_id "
            "and source.source_key=value.source_key and source.record_key=value.record_key"
        ).format(sql.Identifier(schema))
    # Presence was captured in the same immutable input snapshot. The final
    # gate/CAS makes plain INSERT + set UPDATE safe and avoids speculative
    # ON CONFLICT index probes for every newly captured row.
    existing = sql.Identifier("pg_temp", "api_existing_" + table)
    is_existing = sql.SQL("exists(select 1 from {} present where {})").format(
        existing,
        sql.SQL(" and ").join(
            sql.SQL("present.{}=value.{}").format(sql.Identifier(key), sql.Identifier(key))
            for key in keys
        ),
    )
    writable = table not in EMPTY and meta["can_update"]
    await cur.execute(
        sql.SQL("insert into {} ({}) select {} from {} value{} where {}").format(
            target,
            sql.SQL(",").join(map(sql.Identifier, columns)),
            sql.SQL(",").join(select),
            stage,
            source_join,
            sql.SQL("not ") + is_existing if writable else sql.SQL("true"),
        )
    )
    count += cur.rowcount
    if writable:
        assignments = sql.SQL(",").join(
            sql.SQL("{}={}").format(sql.Identifier(name), value)
            for name, value in zip(columns, select, strict=True)
            if name not in keys
        )
        match = sql.SQL(" and ").join(
            sql.SQL("target.{}=value.{}").format(sql.Identifier(key), sql.Identifier(key))
            for key in keys
        )
        # Retiring the prior current budget before inserting its replacement
        # may already have installed that row's exact final revision. Count it
        # once and keep the retained OCC trigger; do not issue a second write
        # of the same revision. Every other table retains its normal update.
        changed = (
            sql.SQL("to_jsonb(target) is distinct from to_jsonb(value)")
            if table == "cloud_project_budget_versions"
            else sql.SQL("true")
        )
        await cur.execute(
            sql.SQL("update {} target set {} from {} value{} where {} and {} and {}").format(
                target, assignments, stage, source_join, match, is_existing, changed
            )
        )
        count += cur.rowcount
    return count


async def install_candidate(publisher, plan, *, claim, user):
    from .api_storage_admission import check_storage

    await check_storage(publisher.repo._pool, kind="candidate", owner_id=plan["candidate_id"])
    # Autovacuum/analyze or a brief reader can hold a child relation even after
    # the input fence succeeds. Roll back the whole attempt, then recheck every
    # fence using the same immutable candidate. Total budget remains five sec.
    async with asyncio.timeout(FINAL_SECONDS):
        for attempt in range(3):
            try:
                return await _install_candidate(publisher, plan, claim=claim, user=user)
            except LockNotAvailable:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.05)


async def _install_candidate(publisher, plan, *, claim, user):
    from .api_atomic_publication import _TransactionPool
    from .api_nightly_schedule import ApiNightlySchedule
    from .api_paged_publication import _admit_inputs, require_publication_enabled
    from .api_paged_sources import admit_source

    conn, manifest, payload = plan["connection"], plan["manifest"], plan["payload"]
    schema = manifest["schema"]
    # Metadata work and output hashing never extend the writer window.
    async with conn.cursor() as cur:
        current = await _metadata(cur, schema, plan["metadata"])
        if digest(current) != manifest["schema_hash"]:
            raise ApiCandidateStale("api_candidate_schema_changed")
        row = await (
            await cur.execute("select stage_id from pg_temp.api_workspace_identity")
        ).fetchone()
        if row["stage_id"] != manifest["stage_id"]:
            raise ValueError("api_candidate_private_stage_changed")
    await conn.commit()
    tables = set(manifest["tables"])
    if not tables <= TABLES - CONTROL:
        raise ValueError("api_candidate_table_not_allowed")
    if manifest["publication_mode"] != os.environ.get("BUSINESS_PROJECT_PUBLICATION_MODE", "eager"):
        raise ApiCandidateStale("api_candidate_publication_mode_changed")
    ordered = _order(tables, plan["metadata"])
    async with asyncio.timeout(FINAL_SECONDS):
        async with conn.transaction():
            async with conn.cursor() as cur:
                await cur.execute("set local lock_timeout='100ms'")
                await cur.execute("set local statement_timeout='4s'")
                await cur.execute("set local idle_in_transaction_session_timeout='2s'")
                await _admit_inputs(cur, org_id=user.org_id)
                await cur.execute(
                    "select * from business_api_atomic_batches where batch_id=%s "
                    "and org_id=%s and user_id=%s for update",
                    (plan["result"]["batch_id"], user.org_id, user.user_id),
                )
                batch = await cur.fetchone()
                if not batch:
                    raise ValueError("api_atomic_batch_not_found")
                if batch["state"] == "published":
                    return batch["result"]
                require_publication_enabled(allow_deferred=True)
                require_hot_promotion()
                await publisher.schedule._active(cur, claim, user)
                if await input_fence(cur) != manifest["input_fence"]:
                    raise ApiCandidateStale("api_projection_inputs_changed")
                if await job_fence(cur, schema, lock=True) != manifest["job_fence"]:
                    raise ApiCandidateStale("api_projection_jobs_changed")
                if (
                    digest(batch["prepared_payload"]) != batch["request_hash"]
                    or batch["prepared_payload"] != payload
                ):
                    raise ValueError("api_atomic_batch_changed")
                await cur.execute(
                    "select * from business_api_publication_candidates where candidate_id=%s "
                    "and batch_id=%s and org_id=%s and user_id=%s for update",
                    (plan["candidate_id"], plan["result"]["batch_id"], user.org_id, user.user_id),
                )
                candidate = await cur.fetchone()
                if (
                    not candidate
                    or candidate["state"] != "prepared"
                    or owner_identity(candidate) != claim_identity(claim)
                    or candidate["manifest"] != manifest
                    or candidate["result"] != plan["result"]
                ):
                    raise ValueError("api_candidate_seal_changed")
                await cur.execute(
                    "select table_key,operation,page_no,payload_bytes,payload_hash,"
                    "jsonb_array_length(payload) as rows from business_api_publication_pages "
                    "where candidate_id=%s order by table_key,operation,page_no",
                    (plan["candidate_id"],),
                )
                pages = [dict(row) for row in await cur.fetchall()]
                if digest(pages) != manifest["page_root"]:
                    raise ValueError("api_candidate_pages_changed")
                stage = ApiSourceStaging(publisher.repo)
                completions = []
                for run in payload["flows"].values():
                    row, context = await admit_source(cur, stage, run, user=user)
                    if (
                        row["state"] != "captured"
                        or digest(row["normalized_manifest"]) != run["candidate"]["mapped_hash"]
                    ):
                        raise ApiCandidateStale("api_candidate_capture_changed")
                    await cur.execute(
                        "select revision from business_revisions where entity_key=%s",
                        ("source_rows:" + run["source_key"],),
                    )
                    revision = await cur.fetchone()
                    if int((revision or {}).get("revision") or 0) != context.lease.base_revision:
                        raise ApiCandidateStale("api_source_revision_changed")
                    completions.append((run, context))
                if set(manifest.get("hot_relations", {})) != HOT:
                    raise ValueError("api_hot_relations_incomplete")
                for descriptor in manifest["hot_relations"].values():
                    await cur.execute(
                        "select api_promote_hot_relation(%s,%s)",
                        (plan["candidate_id"], Jsonb(descriptor)),
                    )
                # This is not visible until the entire commit succeeds.
                # Protected readers retain the old generation; new readers
                # wait behind these short parent locks, then start a snapshot.
                await cur.execute(
                    "update business_api_publication_candidates set state='published' where candidate_id=%s",
                    (plan["candidate_id"],),
                )
                # FK children disappear before parent removal; parent additions
                # and updates precede their dependent sealed output rows.
                operations = {(page["table_key"], page["operation"]) for page in pages}
                expected = {
                    operation: sum(
                        page["rows"]
                        for page in pages
                        if (page["table_key"], page["operation"]) == operation
                    )
                    for operation in operations
                }
                for name in reversed(ordered):
                    if name in HOT:
                        continue
                    if (name, "delete") in operations:
                        if (
                            await _install_table(
                                cur, schema, name, plan["metadata"][name], "delete"
                            )
                            != expected[(name, "delete")]
                        ):
                            raise ValueError(
                                "api_candidate_install_count_changed:" + name + ":delete"
                            )
                for name in ordered:
                    if name in HOT:
                        continue
                    if (name, "upsert") in operations:
                        if (
                            await _install_table(
                                cur, schema, name, plan["metadata"][name], "upsert"
                            )
                            != expected[(name, "upsert")]
                        ):
                            raise ValueError(
                                "api_candidate_install_count_changed:" + name + ":upsert"
                            )
                # Physical cache bindings were sealed against the staged source
                # relation before the gate. Verify, never rebuild them here.
                await cur.execute(
                    "select exists(select 1 from business_source_content_fingerprints f join source_transactions s "
                    "on s.org_id=f.org_id and s.source_key=f.source_key and s.record_key=f.record_key where f.source_xmin is distinct from s.xmin::text "
                    "union all select 1 from business_source_fingerprint_rows f join source_transactions s "
                    "on s.org_id=f.org_id and s.source_key=f.source_key and s.record_key=f.record_key "
                    "where f.input_binding is distinct from s.fingerprint_input_version::text || '/' || f.row_fingerprint) as invalid"
                )
                if (await cur.fetchone())["invalid"]:
                    raise ValueError("api_candidate_source_binding_changed")
                for run, context in completions:
                    capture = next(
                        item for item in manifest["captures"] if item["run_id"] == run["run_id"]
                    )
                    if digest(capture["prepared_request"]) != capture["request_hash"]:
                        raise ValueError("api_candidate_capture_changed")
                    await cur.execute(
                        "update business_api_capture_runs set state='source_committed',prepared_request=%s,"
                        "request_hash=%s,result=%s,updated_at=now() where run_id=%s",
                        (
                            Json(capture["prepared_request"]),
                            capture["request_hash"],
                            Jsonb(capture["result"]),
                            run["run_id"],
                        ),
                    )
                    await stage.refresh.finish(
                        cur,
                        context,
                        user=user,
                        session_id=run["session_id"],
                        audit_id=capture["audit_id"],
                        source_batch_id=capture["source_batch_id"],
                    )
                    await cur.execute(
                        "update business_api_storage_admissions set completed_at=clock_timestamp() "
                        "where org_id='local' and owner_kind='capture' and owner_id=%s and completed_at is null",
                        (str(run["run_id"]),),
                    )
                await cur.execute(
                    "select revision from business_projection_revisions where projection_key='project_rollup'"
                )
                if int((await cur.fetchone())["revision"]) != plan["result"]["financial_revision"]:
                    raise ValueError("api_candidate_financial_head_changed")
                await cur.execute(
                    "select count(*) as n from source_transactions where coalesce(is_deleted,0)=0"
                )
                if (await cur.fetchone())["n"] != plan["result"]["sources"]:
                    raise ValueError("api_candidate_source_coverage_changed")
                require_publication_enabled(allow_deferred=True)
                require_hot_promotion()
                from .api_business_source_sets import seal_business_set

                await seal_business_set(cur, plan["result"]["batch_id"], plan["result"]["business_members"])
                await cur.execute(
                    "update business_api_atomic_batches set state='published',result=%s where batch_id=%s",
                    (Jsonb(plan["result"]), plan["result"]["batch_id"]),
                )
                await cur.execute(
                    "update business_api_publication_candidates set state='published' where candidate_id=%s",
                    (plan["candidate_id"],),
                )
                await ApiNightlySchedule(_TransactionPool(conn)).finish(
                    claim, user=user, snapshots=payload["snapshots"]
                )
                await cur.execute(
                    "select pg_notify('costflow_business_events',coalesce(max(event_sequence),0)::text) from business_change_events"
                )
    return plan["result"]

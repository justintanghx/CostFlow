"""Seal bounded immutable differences from the private API calculation."""

import os
import time
import uuid
from contextlib import asynccontextmanager

from psycopg import sql
from psycopg.types.json import Jsonb

from .api_calculation_workspace import (
    CONTROL,
    EMPTY,
    HOT,
    MAX_WORKING_BYTES,
    PRUNE,
    calculation_workspace,
)
from .api_candidate_recovery import register_candidate
from .api_source_staging import MAX_RUN_BYTES, digest, encoded

PAGE_ROWS = 500
PAGE_BYTES = 8 * 1024 * 1024
_CACHE_COLUMNS = {
    "source_transactions": ["fingerprint_input_version"],
    "business_source_content_fingerprints": ["source_xmin"],
    "business_source_fingerprint_rows": ["input_binding"],
}


def _same_key(metadata, left, right):
    return sql.SQL(" and ").join(
        sql.SQL("{}.{}={}.{}").format(
            sql.Identifier(left), sql.Identifier(key), sql.Identifier(right), sql.Identifier(key)
        )
        for key in metadata["pk"]
    )


def _difference(schema, table, metadata, operation, *, typed=False):
    private, public = sql.Identifier("pg_temp", table), sql.Identifier(schema, table)
    order = sql.SQL(",").join(
        sql.Identifier("n" if operation == "upsert" else "o", key) for key in metadata["pk"]
    )
    ignored = _CACHE_COLUMNS.get(table, [])
    if operation == "delete":
        pairs = sql.SQL(",").join(
            part for key in metadata["pk"] for part in (sql.Literal(key), sql.Identifier("o", key))
        )
        body = sql.SQL("jsonb_build_object({})").format(pairs)
        selection = (
            sql.SQL(",").join(sql.Identifier("o", key) for key in metadata["pk"])
            if typed
            else sql.SQL("{}::text as body").format(body)
        )
        scope = sql.SQL("")
        if table in {"business_project_analysis_rows", "business_project_runtime_snapshots"}:
            scope = sql.SQL(
                " and exists(select 1 from pg_temp.business_project_analysis_heads h "
                "left join {}.business_project_analysis_heads old on old.org_id=h.org_id and old.project_id=h.project_id "
                "where h.org_id=o.org_id and h.project_id=o.project_id and h.revision is distinct from old.revision)"
            ).format(sql.Identifier(schema))
        return sql.SQL(
            "select {} from {} o left join {} n on {} where n.{} is null{} order by {}"
        ).format(
            selection,
            public,
            private,
            _same_key(metadata, "o", "n"),
            sql.Identifier(metadata["pk"][0]),
            scope,
            order,
        )
    if table == "business_change_events":
        body = sql.SQL("to_jsonb(n)-'event_sequence'")
    else:
        body = sql.SQL("to_jsonb(n)")
    selection = sql.SQL("n.*") if typed else sql.SQL("{}::text as body").format(body)
    if table in EMPTY:
        return sql.SQL("select {} from {} n order by {}").format(selection, private, order)
    compare = sql.SQL("(to_jsonb(n)-{}::text[]) is distinct from (to_jsonb(o)-{}::text[])").format(
        sql.Literal(ignored), sql.Literal(ignored)
    )
    return sql.SQL(
        "select {} from {} n left join {} o on {} where o.{} is null or {} order by {}"
    ).format(
        selection,
        private,
        public,
        _same_key(metadata, "n", "o"),
        sql.Identifier(metadata["pk"][0]),
        compare,
        order,
    )


async def _write_page(cur, candidate, table, operation, number, rows):
    payload = "[" + ", ".join(rows) + "]"
    await cur.execute(
        """with body as (select %s::jsonb as value)
      insert into business_api_publication_pages
      (candidate_id,table_key,operation,page_no,payload,payload_bytes,payload_hash)
      select %s,%s,%s,%s,value,octet_length(value::text),
        encode(sha256(convert_to(value::text,'UTF8')),'hex') from body
      returning table_key,operation,page_no,payload_bytes,payload_hash,jsonb_array_length(payload) as rows""",
        (payload, candidate, table, operation, number),
    )
    return dict(await cur.fetchone())


@asynccontextmanager
async def prepare_publication_candidate(publisher, batch_id, *, claim, user, progress=None):
    """Resolve every known failed preparation, including cancellation before yield."""
    candidate_id = str(uuid.uuid4())
    try:
        async with _prepare_publication_candidate(
            publisher,
            batch_id,
            candidate_id=candidate_id,
            claim=claim,
            user=user,
            progress=progress,
        ) as plan:
            yield plan
    except BaseException:
        # The inner workspace has closed and rolled back any uncommitted hot
        # build first. A crash still needs recovery, but handled failures must
        # not pin durable pages or detached generations as active forever.
        async with publisher.repo._pool.connection() as conn:
            await conn.execute(
                "update business_api_publication_candidates set state='superseded', "
                "manifest=coalesce(manifest,%s),result=coalesce(result,'{}'::jsonb) "
                "where candidate_id=%s and state in ('creating','prepared')",
                (Jsonb({"protocol": "api.financial.incomplete.v1"}), candidate_id),
            )
        raise


@asynccontextmanager
async def _prepare_publication_candidate(
    publisher, batch_id, *, candidate_id, claim, user, progress=None
):
    """Calculate using retained rules, then persist only sealed changed outputs."""
    from .api_atomic_publication import _TransactionPool
    from .api_paged_publication import ApiPagedPublication
    from .postgres_repository import PostgresBusinessRepository
    from .source_refresh import PostgresSourceRefresh

    async with publisher.repo._pool.connection() as conn:
        row = await (
            await conn.execute(
                "select prepared_payload,request_hash from business_api_atomic_batches "
                "where batch_id=%s and org_id=%s and user_id=%s and state='prepared'",
                (batch_id, user.org_id, user.user_id),
            )
        ).fetchone()
    if not row or digest(row["prepared_payload"]) != row["request_hash"]:
        raise ValueError("api_atomic_batch_changed")
    payload = row["prepared_payload"]
    pages, total, touched = [], 0, set()
    started = time.monotonic()
    renewed = started
    # Bind the durable owner BEFORE private cloning or large disk reservations.
    # The workspace independently verifies this exact schema before calculation.
    from .api_calculation_workspace import EAGER, TABLES, _metadata

    tables = TABLES - EAGER if os.environ.get("BUSINESS_PROJECT_PUBLICATION_MODE") == "deferred_v1" else TABLES
    async with publisher.repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            schema = (await (await cur.execute("select current_schema() as name")).fetchone())["name"]
            schema_hash = digest(await _metadata(cur, schema, tables))
    await register_candidate(
        publisher.repo._pool, candidate_id=candidate_id, batch_id=batch_id,
        input_fence=payload["input_fence"], schema_hash=schema_hash, claim=claim, user=user,
    )

    async def renew():
        nonlocal renewed
        if progress is not None and time.monotonic() - renewed >= 20:
            await progress()
            renewed = time.monotonic()
        from .api_storage_admission import check_storage

        await check_storage(publisher.repo._pool, kind="candidate", owner_id=candidate_id)

    async with calculation_workspace(
        publisher.repo, batch_id=batch_id, payload=payload, claim=claim, storage_candidate_id=candidate_id
    ) as scratch:
        if scratch["schema_hash"] != schema_hash:
            raise ValueError("api_candidate_schema_changed")
        private_repo = PostgresBusinessRepository(
            publisher.repo._dsn, connection_pool=_TransactionPool(scratch["connection"])
        )
        private_repo.source_refresh = PostgresSourceRefresh(private_repo._pool)
        private = ApiPagedPublication(private_repo)
        for name in ("_run_jobs", "_verify", "_business"):
            if name in publisher.__dict__:
                setattr(private, name, publisher.__dict__[name])
        # The retained path is now an isolated calculator. Its outer READ ONLY
        # transaction cannot commit business state or deliver notifications.
        result = await private._calculate_transaction(batch_id, claim=claim, user=user)
        await renew()
        calculation_seconds = time.monotonic() - started
        async with publisher.repo._pool.connection() as output:
            async with output.cursor() as writer:
                # Hot current relations have their own immutable, indexed
                # generation roots. Do not duplicate their full bodies into
                # JSON audit pages or parse them again at final publication.
                for table in sorted(scratch["metadata"].keys() - CONTROL - HOT):
                    for operation in ("upsert", "delete") if table in PRUNE else ("upsert",):
                        rows, size, number = [], 2, 0
                        stage_name = (
                            "api_delta_" if operation == "upsert" else "api_delete_"
                        ) + table
                        await scratch["connection"].raw.execute(
                            sql.SQL("insert into pg_temp.{} ").format(sql.Identifier(stage_name))
                            + _difference(
                                scratch["schema"],
                                table,
                                scratch["metadata"][table],
                                operation,
                                typed=True,
                            )
                        )
                        if operation == "upsert" and table not in EMPTY:
                            await scratch["connection"].raw.execute(
                                sql.SQL(
                                    "insert into pg_temp.{} select {} from pg_temp.{} n join {}.{} o on {}"
                                ).format(
                                    sql.Identifier("api_existing_" + table),
                                    sql.SQL(",").join(
                                        sql.Identifier("n", key)
                                        for key in scratch["metadata"][table]["pk"]
                                    ),
                                    sql.Identifier(stage_name),
                                    sql.Identifier(scratch["schema"]),
                                    sql.Identifier(table),
                                    _same_key(scratch["metadata"][table], "n", "o"),
                                )
                            )
                        body = (
                            "to_jsonb(stage)-'event_sequence'"
                            if table == "business_change_events"
                            else "to_jsonb(stage)"
                        )
                        query = sql.SQL(
                            "select " + body + "::text as body from pg_temp.{} stage order by {}"
                        ).format(
                            sql.Identifier(stage_name),
                            sql.SQL(",").join(
                                sql.Identifier("stage", k) for k in scratch["metadata"][table]["pk"]
                            ),
                        )
                        if table == "business_change_events":
                            query = sql.SQL(
                                "select (to_jsonb(stage)-'event_sequence')::text as body from pg_temp.{} stage order by event_sequence"
                            ).format(sql.Identifier(stage_name))
                        async with scratch["connection"].raw.cursor(
                            name="api_export_" + uuid.uuid4().hex
                        ) as reader:
                            await reader.execute(query)
                            while True:
                                chunk = await reader.fetchmany(8)
                                if not chunk:
                                    break
                                for item in chunk:
                                    body = item["body"]
                                    length = len(body.encode("utf-8"))
                                    if length + 2 > PAGE_BYTES:
                                        raise ValueError("api_candidate_row_byte_bound")
                                    if rows and (
                                        len(rows) >= PAGE_ROWS or size + length + 2 > PAGE_BYTES
                                    ):
                                        await renew()
                                        page = await _write_page(
                                            writer, candidate_id, table, operation, number, rows
                                        )
                                        pages.append(page)
                                        total += page["payload_bytes"]
                                        if total > MAX_RUN_BYTES:
                                            raise ValueError("api_candidate_output_byte_bound")
                                        number += 1
                                        rows, size = [], 2
                                        await renew()
                                    rows.append(body)
                                    size += length + 2
                                await renew()
                        if rows:
                            await renew()
                            page = await _write_page(
                                writer, candidate_id, table, operation, number, rows
                            )
                            pages.append(page)
                            total += page["payload_bytes"]
                        if total > MAX_RUN_BYTES:
                            raise ValueError("api_candidate_output_byte_bound")
                        if rows or number:
                            touched.add(table)
                captures = []
                async with scratch["connection"].cursor() as source_cursor:
                    for run in payload["flows"].values():
                        await source_cursor.execute(
                            "select prepared_request,request_hash,result from business_api_capture_runs where run_id=%s",
                            (run["run_id"],),
                        )
                        capture = dict(await source_cursor.fetchone())
                        await source_cursor.execute(
                            "select state from business_source_refresh_runs where run_id=%s",
                            (run["run_id"],),
                        )
                        state = (await source_cursor.fetchone())["state"]
                        captures.append(
                            {
                                "run_id": run["run_id"],
                                "audit_id": state["audit_id"],
                                "source_batch_id": state["source_batch_id"],
                                **capture,
                            }
                        )
                pages.sort(key=lambda page: (page["table_key"], page["operation"], page["page_no"]))
                manifest = {
                    "protocol": "api.financial.candidate.v1",
                    "input_fence": payload["input_fence"],
                    "schema": scratch["schema"],
                    "schema_hash": scratch["schema_hash"],
                    "stage_id": scratch["stage_id"],
                    "job_fence": scratch["job_fence"],
                    "captures": captures,
                    "publication_mode": os.environ.get(
                        "BUSINESS_PROJECT_PUBLICATION_MODE", "eager"
                    ),
                    "tables": {name: scratch["metadata"][name] for name in sorted(touched)},
                    "pages": pages,
                    "page_root": digest(pages),
                    "bytes": total,
                    "working_bytes": scratch["working_bytes"],
                    "calculation_seconds": calculation_seconds,
                    "preparation_seconds": time.monotonic() - started,
                }
                if len(encoded(manifest)) > 2 * 1024 * 1024:
                    raise ValueError("api_candidate_manifest_byte_bound")
        raw = scratch["connection"].raw
        readonly = await (await raw.execute("show transaction_read_only")).fetchone()
        if readonly["transaction_read_only"] != "on":
            raise ValueError("api_private_readonly_boundary_changed")
        # Only temporary DML can commit in this transaction. Notifications and
        # input locks were suppressed; immutable pages are already durable.
        await raw.commit()
        hot_started = time.monotonic()
        hot_relations = {}
        async with raw.cursor() as builder:
            for table in ("source_transactions", *sorted(HOT - {"source_transactions"})):
                await renew()
                row = await (
                    await builder.execute(
                        "select api_create_hot_relation(%s,%s) as name", (candidate_id, table)
                    )
                ).fetchone()
                names = [
                    c["attname"]
                    for c in scratch["metadata"][table]["columns"]
                    if not c["attgenerated"]
                ]
                columns = sql.SQL(",").join(map(sql.Identifier, names))
                selection = []
                join = sql.SQL("")
                for name in names:
                    if table == "business_source_content_fingerprints" and name == "source_xmin":
                        selection.append(sql.SQL("coalesce(source.xmin::text,value.source_xmin)"))
                    elif table == "business_source_fingerprint_rows" and name == "input_binding":
                        selection.append(
                            sql.SQL(
                                "coalesce(source.fingerprint_input_version::text || '/' || value.row_fingerprint,value.input_binding)"
                            )
                        )
                    else:
                        selection.append(sql.Identifier("value", name))
                if table in {
                    "business_source_content_fingerprints",
                    "business_source_fingerprint_rows",
                }:
                    join = sql.SQL(
                        " left join {}.{} source on source.org_id=value.org_id and source.source_key=value.source_key and source.record_key=value.record_key"
                    ).format(
                        sql.Identifier(scratch["schema"]),
                        sql.Identifier(hot_relations["source_transactions"]["relation"]),
                    )
                await builder.execute(
                    sql.SQL("insert into {}.{} ({}) select {} from pg_temp.{} value{}").format(
                        sql.Identifier(scratch["schema"]),
                        sql.Identifier(row["name"]),
                        columns,
                        sql.SQL(",").join(selection),
                        sql.Identifier(table),
                        join,
                    )
                )
                sealed = await (
                    await builder.execute(
                        "select api_seal_hot_relation(%s,%s) as descriptor", (candidate_id, table)
                    )
                ).fetchone()
                hot_relations[table] = sealed["descriptor"]
                if sum(item["bytes"] for item in hot_relations.values()) > MAX_WORKING_BYTES:
                    raise ValueError("api_hot_total_byte_bound")
        await raw.commit()
        manifest["hot_relations"] = hot_relations
        manifest["hot_bytes"] = sum(item["bytes"] for item in hot_relations.values())
        manifest["hot_build_seconds"] = time.monotonic() - hot_started
        manifest["preparation_seconds"] = time.monotonic() - started
        if len(encoded(manifest)) > 2 * 1024 * 1024:
            raise ValueError("api_candidate_manifest_byte_bound")
        async with publisher.repo._pool.connection() as seal:
            sealed = await seal.execute(
                "update business_api_publication_candidates set state='prepared',manifest=%s,result=%s "
                "where candidate_id=%s and state='creating'",
                (Jsonb(manifest), Jsonb(result), candidate_id),
            )
            if sealed.rowcount != 1:
                raise ValueError("api_candidate_seal_changed")
        async with raw.cursor() as clean:
            await clean.execute(
                "select relname from pg_class where relnamespace=pg_my_temp_schema() and relkind='v'"
            )
            views = [row["relname"] for row in await clean.fetchall()]
            if views:
                await clean.execute(
                    sql.SQL("drop view {} cascade").format(
                        sql.SQL(",").join(sql.Identifier("pg_temp", name) for name in views)
                    )
                )
            await clean.execute(
                sql.SQL("drop table {} cascade").format(
                    sql.SQL(",").join(
                        sql.Identifier("pg_temp", name)
                        for name in sorted(
                            scratch["metadata"].keys() | {"costflow_source_import_stage"}
                        )
                    )
                )
            )
            await clean.execute(
                sql.SQL("set search_path={}").format(sql.Identifier(scratch["schema"]))
            )
        await raw.commit()
        # CTAS deltas have no planner statistics. Populate them before the
        # writer gate so source/cache joins cannot choose a quadratic plan.
        async with raw.cursor() as statistics:
            for page_table in sorted(touched):
                await statistics.execute(
                    sql.SQL("analyze pg_temp.{}").format(sql.Identifier("api_delta_" + page_table))
                )
                await statistics.execute(
                    sql.SQL("analyze pg_temp.{}").format(
                        sql.Identifier("api_existing_" + page_table)
                    )
                )
                if page_table in PRUNE:
                    await statistics.execute(
                        sql.SQL("analyze pg_temp.{}").format(
                            sql.Identifier("api_delete_" + page_table)
                        )
                    )
        await raw.commit()
        yield {
            "candidate_id": candidate_id,
            "manifest": manifest,
            "result": result,
            "payload": payload,
            "connection": raw,
            "metadata": scratch["metadata"],
        }

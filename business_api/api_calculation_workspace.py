"""One private, database-enforced read-only workspace for API calculations.

Only the fixed dependency publisher's working relations are shadowed. Ordinary
manual readers remain in the same repeatable snapshot; audit histories are not
copied. Closing this dedicated connection destroys all private working data.
"""

import os
import re
import uuid
from contextlib import asynccontextmanager

from psycopg import sql

from .api_leaf_preparation import input_fence
from .api_source_staging import digest
from .hot_read_snapshot import HOT_TABLES
from .postgres_bulk import _SOURCE_IMPORT_COPY_COLUMNS

MAX_WORKING_BYTES = 256 * 1024 * 1024
HOT = frozenset(HOT_TABLES)

CURRENT = frozenset(
    {
        "business_api_entity_bindings",
        "business_api_flow_ownership",
        "business_contract_attribution_rows",
        "business_contract_rollup_rows",
        "business_dependency_revisions",
        "business_flow_leaf_financial_fingerprints",
        "business_flow_projection_leaf_rows",
        "business_project_financial_heads",
        "business_projection_revisions",
        "business_revisions",
        "business_source_content_fingerprints",
        "business_source_fingerprint_rows",
        "business_source_metadata",
        "business_source_snapshot_manifests",
        "business_supplier_rollup_rows",
        "business_supplier_scope_code_cache",
        "business_vendor_resolution_rows",
        "cloud_contract_ledger",
        "cloud_project_budget_tabs",
        "cloud_project_master",
        "cloud_provisional_project_names",
        "cloud_vendor_master",
        "source_transactions",
    }
)
EMPTY = frozenset(
    {
        "business_change_events",
        "business_source_fingerprint_outputs",
        "cloud_source_import_versions",
        "source_import_batches",
    }
)
OUTPUTS = frozenset(
    {
        "business_contract_rollup_outputs",
        "business_flow_projection_outputs",
        "business_project_rollup_outputs",
        "business_supplier_rollup_outputs",
        "business_vendor_resolution_outputs",
    }
)
HISTORY = frozenset(
    {
        "cloud_project_budget_versions",
        "business_compute_jobs",
        "business_mutations",
        "business_project_financial_presentations",
        "business_project_financial_publications",
        "business_project_financial_seals",
        "business_project_financial_versions",
        "business_project_terminal_coverage",
    }
)
EAGER = frozenset(
    {
        "business_project_analysis_heads",
        "business_project_analysis_rows",
        "business_project_runtime_snapshots",
        "business_project_content_heads",
        "business_project_content_nodes",
    }
)
CONTROL = frozenset(
    {
        "business_api_atomic_batches",
        "business_api_capture_runs",
        "business_api_schedules",
        "business_api_schedule_slots",
        "business_source_refresh_heads",
        "business_source_refresh_runs",
    }
)
TABLES = CURRENT | EMPTY | OUTPUTS | HISTORY | CONTROL | EAGER
# History/receipt removals are never inferred from an intentionally partial copy.
PRUNE = (
    frozenset(
        {
            "business_contract_attribution_rows",
            "business_contract_rollup_rows",
            "business_flow_leaf_financial_fingerprints",
            "business_flow_projection_leaf_rows",
            "business_project_financial_heads",
            "business_source_fingerprint_rows",
            "business_supplier_rollup_rows",
            "business_vendor_resolution_rows",
        }
    )
    | EAGER
)


class _Cursor:
    def __init__(self, cursor, connection):
        self.raw, self.connection = cursor, connection

    def __getattr__(self, name):
        return getattr(self.raw, name)

    async def __aenter__(self):
        await self.raw.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self.raw.__aexit__(*args)

    async def execute(self, query, params=None, **kwargs):
        text = query.as_string(self.raw.connection) if hasattr(query, "as_string") else str(query)
        if re.search(r"\bpg_(?:try_)?advisory_", text, re.I):
            if not text.lstrip().lower().startswith("select "):
                raise ValueError("api_private_unrecognized_advisory_statement")
            return await self.raw.execute("select true as acquired")
        if re.search(r"\bpg_notify\s*\(", text, re.I):
            if re.match(r"\s*select\s+pg_notify\s*\(", text, re.I):
                return await self.raw.execute("select null::text as notified")
            text, count = re.subn(
                r"pg_notify\s*\(\s*'costflow_business_events'\s*,\s*event_sequence::text\s*\)",
                "null::text",
                text,
                flags=re.I,
            )
            if count != 1 or re.search(r"\bpg_notify\s*\(", text, re.I):
                raise ValueError("api_private_unrecognized_notification")
        stage = "pg_temp.costflow_source_import_stage"
        if re.match(r"\s*create temporary table costflow_source_import_stage\b", text, re.I):
            return await self.raw.execute(f"delete from {stage}")
        if re.fullmatch(r"\s*drop table pg_temp.costflow_source_import_stage\s*", text, re.I):
            return await self.raw.execute(f"delete from {stage}")
        # No live row locks are useful inside this private read snapshot. READ
        # ONLY remains the final guard against accidental permanent writes.
        text = re.sub(
            r"\s+for\s+(?:no\s+key\s+)?(?:update|share|key\s+share)"
            r"(?:\s+(?:nowait|skip\s+locked))?\s*$",
            "",
            text,
            flags=re.I,
        )
        return await self.raw.execute(text, params, **kwargs)


class _Connection:
    def __init__(self, connection):
        self.raw = connection
        self._api_private_calculation = True

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def cursor(self, *args, **kwargs):
        return _Cursor(self.raw.cursor(*args, **kwargs), self)


def _retained_jobs(schema):
    return sql.SQL(
        "base.status in ('queued','leased','running','failed','dead','cancelled') "
        "or base.job_id in(select cancelled.request_scope->>'_coalesced_into_job_id' "
        "from {}.business_compute_jobs cancelled where cancelled.status='cancelled')"
    ).format(sql.Identifier(schema))


async def job_fence(cur, schema, *, lock=False):
    if lock:
        # Queue/bootstrap inserts do not all take the organization gate. A row
        # lock misses those phantoms; this short NOWAIT table lock fences both
        # existing transitions and new jobs through the same bounded commit.
        await cur.execute(
            sql.SQL("lock table {}.business_compute_jobs in share mode nowait").format(
                sql.Identifier(schema)
            )
        )
    await cur.execute(
        sql.SQL("select {}.api_current_job_fence() as hash").format(sql.Identifier(schema))
    )
    return (await cur.fetchone())["hash"]


def _predicate(table, schema, *, batch_id, payload, claim):
    prefix = sql.Identifier(schema)
    runs = [run["run_id"] for run in payload["flows"].values()]
    latest = sql.SQL(
        "(select max(output_revision) from {}.business_project_rollup_outputs)"
    ).format(prefix)
    if table in EMPTY:
        return sql.SQL("false"), ()
    if table in OUTPUTS:
        return sql.SQL("output_revision=(select max(output_revision) from {}.{})").format(
            prefix, sql.Identifier(table)
        ), ()
    if table == "cloud_project_budget_versions":
        return sql.SQL("is_current=1"), ()
    if table == "business_compute_jobs":
        return _retained_jobs(schema), ()
    if table == "business_mutations":
        return sql.SQL(
            "base.entity_type in ('project_master','vendor_master','cost_code_dict') and "
            "base.audit_id in(select base.audit_id from {}.business_compute_jobs base where {})"
        ).format(prefix, _retained_jobs(schema)), ()
    if table in {"business_api_capture_runs", "business_source_refresh_runs"}:
        return sql.SQL("run_id=any(%s::uuid[])"), (runs,)
    if table == "business_api_atomic_batches":
        return sql.SQL("batch_id=%s"), (batch_id,)
    if table == "business_api_schedule_slots":
        return sql.SQL("org_id=%s and slot_date=%s"), ("local", claim.slot_date)
    if table == "business_project_financial_versions":
        return sql.SQL(
            "exists(select 1 from {}.business_project_financial_heads h where "
            "h.org_id=base.org_id and h.project_id=base.project_id "
            "and h.financial_revision=base.financial_revision)"
        ).format(prefix), ()
    if table == "business_project_financial_publications":
        return sql.SQL("output_revision={}").format(latest), ()
    if table == "business_project_financial_presentations":
        return sql.SQL(
            "content_hash in(select presentation_hash from {}.business_project_financial_publications "
            "where output_revision={})"
        ).format(prefix, latest), ()
    if table == "business_project_financial_seals":
        return sql.SQL(
            "input_hash in(select input_hash from {}.business_project_financial_publications "
            "where output_revision={})"
        ).format(prefix, latest), ()
    if table == "business_project_terminal_coverage":
        return sql.SQL(
            "exists(select 1 from {}.business_project_financial_snapshot_read s "
            "where s.org_id=base.org_id and s.output_revision={} and "
            "s.input_proof#>>'{{publication,terminal_coverage_hash}}'=base.content_hash) "
            "or exists(select 1 from {}.business_project_runtime_snapshots s "
            "join {}.business_project_analysis_heads h on h.org_id=s.org_id "
            "and h.project_id=s.project_id and h.revision=s.revision "
            "where s.org_id=base.org_id and s.terminal_coverage_hash=base.content_hash)"
        ).format(prefix, latest, prefix, prefix), ()
    if table in {"business_project_analysis_rows", "business_project_runtime_snapshots"}:
        return sql.SQL(
            "exists(select 1 from {}.business_project_analysis_heads h "
            "where h.org_id=base.org_id and h.project_id=base.project_id and h.revision=base.revision)"
        ).format(prefix), ()
    return sql.SQL("true"), ()


async def _metadata(cur, schema, tables=TABLES):
    result = {}
    if not set(tables) <= TABLES:
        raise ValueError("api_candidate_table_not_allowed")
    for table in sorted(tables):
        await cur.execute(
            """select c.oid,a.attname,a.attgenerated,a.attidentity,
          format_type(a.atttypid,a.atttypmod) as data_type,
          pg_get_expr(d.adbin,d.adrelid) as default_value
          from pg_class c join pg_namespace n on n.oid=c.relnamespace
          join pg_attribute a on a.attrelid=c.oid and a.attnum>0 and not a.attisdropped
          left join pg_attrdef d on d.adrelid=c.oid and d.adnum=a.attnum
          where n.nspname=%s and c.relname=%s order by a.attnum""",
            (schema, table),
        )
        columns = await cur.fetchall()
        if not columns:
            raise ValueError("api_private_schema_missing")
        oid = columns[0]["oid"]
        await cur.execute(
            """select a.attname from pg_index i
          cross join lateral unnest(i.indkey) with ordinality k(attnum,pos)
          join pg_attribute a on a.attrelid=i.indrelid and a.attnum=k.attnum
          where i.indrelid=%s and i.indisprimary order by k.pos""",
            (oid,),
        )
        keys = [row["attname"] for row in await cur.fetchall()]
        await cur.execute(
            "select pg_get_triggerdef(t.oid) as definition,p.proname "
            "from pg_trigger t join pg_proc p on p.oid=t.tgfoid "
            "where t.tgrelid=%s and not t.tgisinternal order by t.tgname",
            (oid,),
        )
        triggers = [dict(row) for row in await cur.fetchall()]
        if not keys or any(
            t["proname"]
            not in {"advance_source_fingerprint_input_version", "cf_reject_stale_write"}
            for t in triggers
        ):
            raise ValueError("api_private_unsupported_table_contract:" + table)
        result[table] = {
            "pk": keys,
            "columns": [{k: v for k, v in row.items() if k != "oid"} for row in columns],
            "triggers": triggers,
        }
        await cur.execute(
            "select parent.relname as name from pg_constraint f "
            "join pg_class parent on parent.oid=f.confrelid "
            "where f.conrelid=%s and f.contype='f'",
            (oid,),
        )
        result[table]["parents"] = sorted(
            {row["name"] for row in await cur.fetchall() if row["name"] != table}
        )
        await cur.execute(
            "select has_table_privilege(current_user,%s,'UPDATE') as can_update,"
            "has_table_privilege(current_user,%s,'DELETE') as can_delete",
            (oid, oid),
        )
        result[table].update(dict(await cur.fetchone()))
    return result


async def _create_views(cur, schema, tables):
    await cur.execute(
        """select c.oid,c.relname,pg_get_viewdef(c.oid,true) as definition
      from pg_class c join pg_namespace n on n.oid=c.relnamespace
      where n.nspname=%s and c.relkind='v'""",
        (schema,),
    )
    views = {row["relname"]: row for row in await cur.fetchall()}
    await cur.execute(
        """select child.relname as child,parent.relname as parent
      from pg_rewrite r join pg_class child on child.oid=r.ev_class
      join pg_depend d on d.objid=r.oid and d.classid='pg_rewrite'::regclass
      join pg_class parent on parent.oid=d.refobjid and d.refclassid='pg_class'::regclass
      where child.oid=any(%s::oid[]) and child.oid<>parent.oid""",
        ([v["oid"] for v in views.values()],),
    )
    dependencies = {name: set() for name in views}
    for row in await cur.fetchall():
        if row["parent"] in views:
            dependencies[row["child"]].add(row["parent"])
    created = set()
    while len(created) < len(views):
        ready = sorted(
            name for name in views if name not in created and dependencies[name] <= created
        )
        if not ready:
            raise ValueError("api_private_view_cycle")
        for name in ready:
            definition = views[name]["definition"]
            for relation in set(tables) | views.keys():
                for prefix in (schema, '"' + schema + '"'):
                    definition = re.sub(
                        r"(?<!\w)" + re.escape(prefix) + r"\." + re.escape(relation) + r"(?!\w)",
                        "pg_temp." + relation,
                        definition,
                    )
            await cur.execute(
                sql.SQL("create temporary view {} as ").format(sql.Identifier(name))
                + sql.SQL(definition)
            )
            created.add(name)


@asynccontextmanager
async def calculation_workspace(repository, *, batch_id, payload, claim, tables=None, storage_candidate_id=None):
    from .api_storage_admission import check_storage, complete_storage

    kind = "candidate" if storage_candidate_id else "preview"
    owner = storage_candidate_id or str(uuid.uuid4())
    await check_storage(repository._pool, kind=kind, owner_id=owner)
    try:
        async with _calculation_workspace(repository, batch_id=batch_id, payload=payload, claim=claim, tables=tables) as workspace:
            yield workspace
    finally:
        await complete_storage(repository._pool, kind=kind, owner_id=owner)


@asynccontextmanager
async def _calculation_workspace(repository, *, batch_id, payload, claim, tables=None):
    """Yield a private cursor/connection; permanent DML is forbidden by PG."""
    async with repository._pool.dedicated_connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select current_schema() as name")
            schema = (await cur.fetchone())["name"]
            if tables is None:
                tables = (
                    TABLES - EAGER
                    if os.environ.get("BUSINESS_PROJECT_PUBLICATION_MODE") == "deferred_v1"
                    else TABLES
                )
            tables = frozenset(tables)
            metadata = await _metadata(cur, schema, tables)
            for table in sorted(tables):
                await cur.execute(
                    sql.SQL("create temporary table {} (like {}.{} including all)").format(
                        sql.Identifier(table), sql.Identifier(schema), sql.Identifier(table)
                    )
                )
                for trigger in metadata[table]["triggers"]:
                    definition = trigger["definition"]
                    definition = re.sub(
                        r"\bON\s+" + re.escape(schema) + r"\." + re.escape(table) + r"\b",
                        "ON pg_temp." + table,
                        definition,
                        count=1,
                    )
                    await cur.execute(definition)
                if table not in CONTROL:
                    await cur.execute(
                        sql.SQL(
                            "create temporary table {} as select * from {}.{} with no data"
                        ).format(
                            sql.Identifier("api_delta_" + table),
                            sql.Identifier(schema),
                            sql.Identifier(table),
                        )
                    )
                    keys = sql.SQL(",").join(map(sql.Identifier, metadata[table]["pk"]))
                    await cur.execute(
                        sql.SQL(
                            "create temporary table {} as select {} from {}.{} with no data"
                        ).format(
                            sql.Identifier("api_delete_" + table),
                            keys,
                            sql.Identifier(schema),
                            sql.Identifier(table),
                        )
                    )
                    await cur.execute(
                        sql.SQL(
                            "create temporary table {} as select {} from {}.{} with no data"
                        ).format(
                            sql.Identifier("api_existing_" + table),
                            keys,
                            sql.Identifier(schema),
                            sql.Identifier(table),
                        )
                    )
            # Preserve the retained eager display's relational cascades. These
            # parents/children are all private and contain only current rows;
            # other FKs are enforced on the real installation, not redirected
            # onto incomplete audit-history copies.
            await cur.execute(
                "select child.relname as child,parent.relname as parent,c.conname,"
                "pg_get_constraintdef(c.oid) as definition from pg_constraint c "
                "join pg_class child on child.oid=c.conrelid join pg_class parent on parent.oid=c.confrelid "
                "join pg_namespace n on n.oid=child.relnamespace "
                "where n.nspname=%s and c.contype='f' and c.confdeltype='c' "
                "and parent.relname in ('business_project_analysis_heads','business_project_content_heads')",
                (schema,),
            )
            for cascade in await cur.fetchall():
                if cascade["child"] not in tables or cascade["parent"] not in tables:
                    continue
                definition = re.sub(
                    r"REFERENCES\s+(?:"
                    + re.escape(schema)
                    + r"\.)?"
                    + re.escape(cascade["parent"])
                    + r"\b",
                    "REFERENCES pg_temp." + cascade["parent"],
                    cascade["definition"],
                )
                definition = re.sub(
                    r"\s+(?:NOT )?DEFERRABLE(?: INITIALLY (?:DEFERRED|IMMEDIATE))?", "", definition
                )
                await cur.execute(
                    sql.SQL("alter table pg_temp.{} add constraint {} ").format(
                        sql.Identifier(cascade["child"]), sql.Identifier(cascade["conname"])
                    )
                    + sql.SQL(definition + " DEFERRABLE INITIALLY DEFERRED")
                )
            # This is private and rolls back; real event IDs are assigned by
            # the final installer, never reserved before concurrent user edits.
            if "business_change_events" in tables:
                await cur.execute("create temporary sequence api_private_event_sequence")
                await cur.execute(
                    "alter table pg_temp.business_change_events alter column event_sequence "
                    "set default nextval('pg_temp.api_private_event_sequence')"
                )
            if "source_transactions" in tables:
                columns = sql.SQL(",").join(map(sql.Identifier, _SOURCE_IMPORT_COPY_COLUMNS))
                await cur.execute(
                    sql.SQL(
                        "create temporary table costflow_source_import_stage as "
                        "select {},0::bigint as _input_ordinal from pg_temp.source_transactions with no data"
                    ).format(columns)
                )
            await _create_views(cur, schema, tables)
            await cur.execute(
                "create temporary table api_workspace_identity(stage_id text primary key)"
            )
            await cur.execute(sql.SQL("set search_path=pg_temp,{}").format(sql.Identifier(schema)))
        await conn.commit()
        await conn.execute("begin")
        try:
            await conn.execute("set transaction isolation level repeatable read read only")
            from .hot_read_snapshot import protect_hot_snapshot_async

            await protect_hot_snapshot_async(conn, schema=schema)
            await conn.execute("set local statement_timeout='60s'")
            size = 0
            async with conn.cursor() as cur:
                # Compare the public vector before shadowing its version tables.
                # Qualified public reads stay in this one MVCC snapshot.
                await cur.execute(
                    sql.SQL("set local search_path={}").format(sql.Identifier(schema))
                )
                if await input_fence(cur, schema=schema) != payload["input_fence"]:
                    raise ValueError("api_projection_inputs_changed")
                jobs = await job_fence(cur, schema)
                for table in sorted(tables):
                    where, params = _predicate(
                        table, schema, batch_id=batch_id, payload=payload, claim=claim
                    )
                    await cur.execute(
                        sql.SQL(
                            "select coalesce(sum(octet_length(row_to_json(base)::text)),0) as bytes "
                            "from {}.{} base where {}"
                        ).format(sql.Identifier(schema), sql.Identifier(table), where),
                        params,
                    )
                    size += (await cur.fetchone())["bytes"]
                    if size > MAX_WORKING_BYTES:
                        raise ValueError("api_private_input_byte_bound")
                    columns = sql.SQL(",").join(
                        sql.Identifier(c["attname"])
                        for c in metadata[table]["columns"]
                        if not c["attgenerated"]
                    )
                    await cur.execute(
                        sql.SQL(
                            "insert into pg_temp.{} ({}) select {} from {}.{} base where {}"
                        ).format(
                            sql.Identifier(table),
                            columns,
                            columns,
                            sql.Identifier(schema),
                            sql.Identifier(table),
                            where,
                        ),
                        params,
                    )
                await cur.execute(
                    sql.SQL("set local search_path=pg_temp,{}").format(sql.Identifier(schema))
                )
                if "source_transactions" in tables:
                    await cur.execute(
                        "update pg_temp.business_source_content_fingerprints f set source_xmin=s.xmin::text "
                        "from pg_temp.source_transactions s where s.org_id=f.org_id and s.source_key=f.source_key and s.record_key=f.record_key"
                    )
                    await cur.execute(
                        "update pg_temp.business_source_fingerprint_rows f "
                        "set input_binding=s.fingerprint_input_version::text || '/' || f.row_fingerprint "
                        "from pg_temp.source_transactions s where s.org_id=f.org_id and s.source_key=f.source_key and s.record_key=f.record_key"
                    )
            stage_id = uuid.uuid4().hex
            await conn.execute("insert into pg_temp.api_workspace_identity values(%s)", (stage_id,))
            connection = _Connection(conn)
            yield {
                "connection": connection,
                "schema": schema,
                "metadata": metadata,
                "schema_hash": digest(metadata),
                "working_bytes": size,
                "stage_id": stage_id,
                "job_fence": jobs,
            }
        finally:
            await conn.rollback()

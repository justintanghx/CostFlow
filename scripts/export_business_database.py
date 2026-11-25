"""Export an organization business database from one read-only PostgreSQL snapshot.

Build from an isolated restored database or read replica using libpq connection
settings. All business rows and desktop views share a repeatable-read transaction.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import sqlite3
import tempfile
import zlib
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Domain tables only. User sessions, credentials, user-specific preferences,
# mutation queues, diagnostics and database administration never enter a client.
BUSINESS_TABLES = tuple(sorted("""
ai_cost_analysis business_contract_attribution_rows business_contract_rollup_rows business_event_scope_heads
business_financial_ledger_comparisons business_financial_ledger_flags
business_financial_ledger_links business_financial_ledgers
business_flow_projection_leaf_rows business_flow_projection_rollups business_flow_projection_rows
business_project_analysis_heads business_project_analysis_rows business_project_financial_heads
business_project_financial_presentations business_project_financial_publications
business_project_financial_versions business_project_rollup_rows business_project_rollup_snapshot_compact
business_project_runtime_snapshots business_retained_flow_recognition business_source_metadata
business_supplier_rollup_rows business_vendor_resolution_rows cell_state cloud_budget_import_batches
cloud_budget_rows cloud_contract_ledger cloud_contract_ledger_lines cloud_contract_row_overrides
cloud_cost_code_dict cloud_cost_code_overrides cloud_cost_snapshots cloud_custom_cell_values
cloud_custom_columns cloud_filter_synonyms cloud_knowledge_base_entries cloud_labor_entries
cloud_labor_recognition_rules cloud_legacy_project_owners cloud_off_process_cost cloud_off_process_payments
cloud_project_budget_tabs cloud_project_budget_versions cloud_project_cost_overrides cloud_project_mapping
cloud_project_master cloud_project_profile cloud_reconciliation_results cloud_report_definitions
cloud_report_revision_versions cloud_report_snapshots cloud_report_versions cloud_source_batches
cloud_source_import_versions cloud_source_rows cloud_source_version_records cloud_vendor_mapping
cloud_vendor_master source_import_batches source_transactions split_rows
""".split()))


def source_records(source, org: str, captured_at: datetime):
    from psycopg import sql

    if captured_at.tzinfo is None:
        raise ValueError("backup capture time must include its timezone")
    edition = source.execute("""SELECT
           (SELECT coalesce(max(delivery_sequence),0) FROM public.business_event_scope_heads WHERE org_id=%s),
           (SELECT count(*) FROM public.cloud_project_master WHERE org_id=%s AND coalesce(is_deleted,0)=0)""",
                             (org, org)).fetchone()
    yield ("edition", org, captured_at.isoformat(), *edition)
    for name in BUSINESS_TABLES:
        table = sql.Identifier("public", name)
        total = source.execute(sql.SQL("SELECT count(*) FROM {} WHERE org_id=%s").format(table), (org,)).fetchone()[0]
        yield ("table", name, total)
        keys = source.execute("""SELECT a.attname FROM pg_index i
               CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(num, pos)
               JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.num
               WHERE i.indrelid=to_regclass(%s) AND i.indisprimary ORDER BY k.pos""",
                              ("public." + name,)).fetchall()
        if not keys:
            raise ValueError(f"no durable row identity for {name}")
        identity_columns = sql.SQL(",").join(sql.Identifier(column) for column, in keys)
        statement = sql.SQL("SELECT json_build_array({})::text,row_to_json(r)::text FROM {} r WHERE org_id=%s")
        with source.cursor(name="desktop_business_export") as cur:
            cur.itersize = 64
            cur.execute(statement.format(identity_columns, table), (org,))
            for identity, raw in cur:
                yield ("row", name, identity, raw)
    yield ("end",)


def import_stream(lines, db, expected_org: str) -> None:
    db.execute("CREATE TABLE edition(org_id TEXT PRIMARY KEY, captured_at TEXT, event_sequence INTEGER, projects INTEGER)")
    db.execute("CREATE TABLE collections(name TEXT PRIMARY KEY, row_count INTEGER NOT NULL)")
    table = ""
    count = expected = 0
    seen = set()
    edition = ended = False
    for record in lines:
        kind, *values = record
        if ended:
            raise ValueError("unexpected data after edition end")
        if kind == "row":
            name, identity, raw = values
            if name != table or not table or count >= expected:
                raise ValueError("unexpected business row")
            # Keep PostgreSQL's exact JSON representation, including decimal
            # amounts. Binary data uses PostgreSQL bytea's hex representation.
            db.execute(f'INSERT INTO "{name}" VALUES (?,?)', (identity, raw))
            count += 1
            continue
        if table and count != expected:
            raise ValueError(f"incomplete business collection: {table}")
        if kind == "edition" and not edition:
            org, captured, sequence, projects = values
            if org != expected_org or type(sequence) is not int or type(projects) is not int:
                raise ValueError("unverified organization or edition")
            db.execute("INSERT INTO edition VALUES (?,?,?,?)", values)
            edition = True
        elif kind == "table" and edition:
            name, expected = values
            if name not in BUSINESS_TABLES or name in seen or type(expected) is not int or expected < 0:
                raise ValueError("invalid business collection")
            seen.add(name)
            db.execute(f'CREATE TABLE "{name}"(identity TEXT PRIMARY KEY, record TEXT NOT NULL CHECK(json_valid(record))) WITHOUT ROWID')
            db.execute("INSERT INTO collections VALUES (?,?)", (name, expected))
            table, count = name, 0
        elif kind == "end" and edition and seen == set(BUSINESS_TABLES):
            ended = True
        else:
            raise ValueError("incomplete or unsupported business edition")
    if not ended:
        raise ValueError("business snapshot interrupted")


def index_project_facts(db: sqlite3.Connection) -> None:
    """Bind each active project to the same head and content hash as the API."""
    db.execute("""CREATE TABLE desktop_project_facts(
        project_id TEXT PRIMARY KEY, revision TEXT, content_hash TEXT, manifest TEXT, payload_gzip BLOB)""")
    db.execute("""CREATE INDEX desktop_project_publication ON business_project_runtime_snapshots
                  (json_extract(record,'$.project_id'),json_extract(record,'$.revision'),json_extract(record,'$.content_hash'))""")
    query = """SELECT json_extract(h.record,'$.project_id'),json_extract(h.record,'$.revision'),
           json_extract(s.record,'$.content_hash'),json_extract(s.record,'$.manifest'),json_extract(s.record,'$.payload_gzip')
        FROM business_project_analysis_heads h JOIN business_project_runtime_snapshots s
          ON json_extract(s.record,'$.project_id')=json_extract(h.record,'$.project_id')
          AND json_extract(s.record,'$.revision')=json_extract(h.record,'$.revision')
          AND json_extract(s.record,'$.content_hash')=json_extract(h.record,'$.manifest.facts.content_hash')
        WHERE json_extract(s.record,'$.view_key')='project_facts'
          AND json_extract(h.record,'$.project_id') IN (SELECT json_extract(record,'$.project_id')
              FROM cloud_project_master WHERE coalesce(json_extract(record,'$.is_deleted'),0)=0)"""
    heads = dict(db.execute("""SELECT json_extract(record,'$.scope_key'),json_extract(record,'$.delivery_sequence')
                               FROM business_event_scope_heads"""))
    for project, revision, digest, manifest, encoded in db.execute(query):
        if not encoded or not encoded.startswith(chr(92) + "x"):
            raise ValueError("project has no portable publication")
        header = json.loads(manifest)
        header["event_sequence"] = max(heads.get(project, 0), heads.get("__org__", 0))
        db.execute("INSERT INTO desktop_project_facts VALUES (?,?,?,?,?)",
                   (project, str(revision), digest, json.dumps(header), bytes.fromhex(encoded[2:])))
    actual = db.execute("SELECT count(*) FROM desktop_project_facts").fetchone()[0]
    projects = db.execute("SELECT projects FROM edition").fetchone()[0]
    if actual != projects:
        raise ValueError(f"project publication coverage {actual}/{projects}")


@contextmanager
def edition_source_snapshot(source, org):
    """Share one immutable set of FLOW inputs across the edition's project queries."""
    from psycopg.errors import InsufficientPrivilege, ReadOnlySqlTransaction

    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.project_grouping import project_directory_sql

    directory = "SELECT * FROM " + project_directory_sql() + " directory"
    inputs = f"WITH {canonical_flow_cost_facts_cte()} SELECT * FROM canonical_flow_cost_facts"
    indexed = True
    try:
        with source.transaction():
            source.execute("CREATE TEMP TABLE costflow_edition_flow AS " + inputs + " WITH NO DATA", (org,))
            source.execute("CREATE INDEX ON pg_temp.costflow_edition_flow(project_id)")
            source.execute("CREATE TEMP TABLE costflow_edition_directory AS " + directory + " WITH NO DATA")
            source.execute("CREATE INDEX ON pg_temp.costflow_edition_directory(org_id, project_id)")
    except (InsufficientPrivilege, ReadOnlySqlTransaction):
        # Hot standbys may not support temporary tables. The original readers
        # consume exactly the same snapshot in either case.
        indexed = False
    with source.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if indexed:
            with source.transaction():
                source.execute("SET LOCAL jit=off")
                source.execute("INSERT INTO pg_temp.costflow_edition_flow " + inputs, (org,))
                source.execute("INSERT INTO pg_temp.costflow_edition_directory " + directory)
            source.execute("ANALYZE pg_temp.costflow_edition_flow")
            source.execute("ANALYZE pg_temp.costflow_edition_directory")
        yield indexed


def edition_read_model_provider(source, org, native_projects, *, indexed_flow=False):
    from copy import deepcopy
    from functools import lru_cache
    from threading import Lock

    from psycopg.rows import dict_row

    from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
    from business_api.empty_flow_coverage import _candidate_query
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.project_grouping import project_directory_sql

    directory = project_directory_sql()
    shared_empty_query, shared_empty_params = _candidate_query(org)
    shared_empty_rows = None
    query_lock = Lock()
    fact_queries = {}
    if indexed_flow:
        for scoped in (False, True):
            for materialized in (False, True):
                original = canonical_flow_cost_facts_cte(project_scoped=scoped, materialized=materialized)
                predicate = "org_id=%s AND project_id=ANY(%s) AND org_id=%s" if scoped else "org_id=%s"
                fact_queries[original] = ("canonical_flow_cost_facts AS (SELECT * FROM pg_temp.costflow_edition_flow "
                                          f"WHERE {predicate})")

    def query(statement, params):
        nonlocal shared_empty_rows
        # Candidate lookups use concurrent workers on this one snapshot.
        # A savepoint must remain paired with its own query until release.
        with query_lock, source.transaction(), source.cursor(row_factory=dict_row) as cur:
            shared_empty = statement == shared_empty_query and tuple(params) == tuple(shared_empty_params)
            if shared_empty and shared_empty_rows is not None:
                return deepcopy(shared_empty_rows)
            # Replace only the full, known canonical subquery. All consumer
            # joins, pagination, aggregates, parameters and row ordering remain
            # those of the original business reader.
            if indexed_flow and directory in statement:
                statement = statement.replace(directory, "pg_temp.costflow_edition_directory")
            for original, cached in fact_queries.items():
                if original in statement:
                    prefix, _, suffix = statement.partition(original)
                    # The project cost-code ancestry query also consumes the
                    # unfiltered leaf CTE for parent candidates. Its rows can
                    # differ from the recognized cost facts in the temp table.
                    if "canonical_flow_cost_facts_project_leaves" not in prefix + suffix:
                        statement = prefix + cached + suffix
                    break
            cur.execute(statement, params)
            rows = cur.fetchall()
            if shared_empty:
                # This unscoped anti-join reads the same original records for
                # every project. Project-specific coverage and proof checks
                # still run on their own inputs in this repeatable-read export.
                shared_empty_rows = deepcopy(rows)
            return rows

    class EditionReadModels(PostgresReadModelProvider):
        _directory_ids = None

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            # These inputs are immutable for the life of the PostgreSQL
            # repeatable-read transaction. Keep only the last project's
            # results and return an owned copy to each view assembler.
            for name in ("project_info", "vendor_master", "cost_code_dict", "_contract_links", "contract_ledger",
                         "off_process_costs", "source_projection_coverage",
                         "project_input_coverage", "scope_status_flow_identity", "financial_summary"):
                reader = lru_cache(maxsize=2)(getattr(self, name))

                def read(*args, _reader=reader, **kwargs):
                    return deepcopy(_reader(*args, **kwargs))

                setattr(self, name, read)

        def complete_analysis_projection(self, *, view_key, project_ids, limit=1000, cursor=""):
            # The organization cost-code reader builds the complete ordered set
            # before slicing each HTTP page. Here the producer and consumer share
            # one immutable local transaction; a larger batch avoids rebuilding
            # that same set for each thousand rows. Cursors still cover overflow.
            if view_key == "cost_code" and len(project_ids) > 1:
                return self.analysis_projection(view_key=view_key, project_ids=project_ids,
                                                limit=65536, max_limit=65536, cursor=cursor)
            if view_key == "payment":
                # Preserve the payment query and aggregation. Small estimated
                # cardinalities otherwise trigger repeated full scans per leaf.
                with source.transaction(force_rollback=True):
                    source.execute("SET LOCAL jit=off")
                    source.execute("SET LOCAL enable_nestloop=off")
                    return super().complete_analysis_projection(view_key=view_key, project_ids=project_ids,
                                                               limit=limit, cursor=cursor)
            return super().complete_analysis_projection(view_key=view_key, project_ids=project_ids,
                                                        limit=limit, cursor=cursor)

        def active_project_ids(self):
            if self._directory_ids is None:
                self._directory_ids = super().active_project_ids()
            return self._directory_ids

        def _flow_scope_generation(self, project_ids, global_revision, generated_at, *, allow_unpublished=False):
            if (len(project_ids) == 1 and project_ids[0].startswith("raw:")
                    and project_ids[0] not in native_projects and project_ids[0] in self.active_project_ids()):
                # The directory's original-name group has no independent facts
                # head. Both its count and its scoped rows come from this same
                # physical FLOW output inside the immutable backup transaction.
                return global_revision, generated_at
            return super()._flow_scope_generation(project_ids, global_revision, generated_at,
                                                  allow_unpublished=allow_unpublished)

        def read_complete_flow_projection_at_event(self, **options):
            if options.get("project_ids"):
                return super().read_complete_flow_projection_at_event(**options)
            # Use the production complete-scan settings on the exporter's
            # injected connection. Roll back only these local planner settings.
            with source.transaction(force_rollback=True):
                source.execute("SET LOCAL jit=off")
                source.execute("SET LOCAL enable_nestloop=off")
                return super().read_complete_flow_projection_at_event(**options)

        def analysis_projection(self, **options):
            selected = options.get("project_ids") or ()
            if len(selected) == 1 and selected[0].startswith("raw:") and selected[0] not in native_projects:
                # Original-name groups have financials and source rows but no
                # project-master facts head. Use the normal scoped projection.
                return self._scoped_analysis_projection(**options)
            return super().analysis_projection(**options)

    return EditionReadModels("", org_id=org, query_runner=query, query_runner_trust_jsonb=True)


async def prepare_views(source, db, org, *, indexed_flow=False):
    initialize_views(db)
    index_report_history(source, db, org)
    native_projects = {row[0] for row in db.execute("SELECT project_id FROM desktop_project_facts")}
    provider = edition_read_model_provider(source, org, native_projects, indexed_flow=indexed_flow)
    projects = tuple(provider.active_project_ids())
    db.executemany("INSERT INTO desktop_scopes VALUES (?)", ((project,) for project in projects))
    await write_scope_views(source, db, org, provider, projects, native_projects)
    await write_scope_views(source, db, org, provider, (), native_projects, include_org=False,
                            project_selections=catalog_selections(db))


def catalog_selections(db):
    """Resolve the cost-owner and project-type pickers from the installed directory."""
    row = db.execute("SELECT payload FROM desktop_views WHERE project_id='__org__' "
                     "AND view_key='project_info' AND project_ids='[]'").fetchone()
    if row is None:
        raise ValueError("business edition has no organization project directory")
    groups = {}
    for item in json.loads(gzip.decompress(row[0]))["rows"]:
        values = item["values"]
        project = str(values.get("project_uid") or values.get("project_id") or values.get("entity_id") or "").strip()
        for dimension in ("project_info_project_type", "project_info_cost_owner"):
            member = str(values.get(dimension) or "").strip()
            if project and member:
                groups.setdefault((dimension, member), set()).add(project)
    return sorted({tuple(sorted(projects)) for projects in groups.values() if len(projects) > 1})


async def write_scope_views(source, db, org, provider, projects, native_projects, *, completed=(),
                            include_org=True, project_selections=()):
    from business_api.models import UserContext
    from business_api.runtime_snapshot_builder import (
        _compact_runtime_payload,
        _runtime_complete_snapshot_payload,
    )
    from costflow.services.cloud_runtime import CLOUD_UI_VIEW_KEYS, PROJECT_FACT_VIEW_KEYS

    user = UserContext(user_id="desktop-business-export", org_id=org, role="guest")
    locations = ([("__org__", ())] if include_org else []) + [(project, ()) for project in projects]
    locations.extend(("__org__", selection) for selection in project_selections)
    for project, selection in locations:
        scopes = ["__org__", *(selection or projects)] if project == "__org__" else ["__org__", project]
        event_sequence, = source.execute("SELECT coalesce(max(delivery_sequence),0) FROM public.business_event_scope_heads "
                                         "WHERE org_id=%s AND scope_key=ANY(%s)", (org, scopes)).fetchone()
        views = CLOUD_UI_VIEW_KEYS | {"source_metadata", "ai_cost_analysis"} if project == "__org__" and not selection else CLOUD_UI_VIEW_KEYS
        for view in sorted(views):
            if not selection and (project, view) in completed:
                continue
            if project == "__org__" and view == "cost_summary_detail":
                continue  # The detailed summary is a single-project view.
            if project in native_projects and view in PROJECT_FACT_VIEW_KEYS:
                continue  # Served from the exact project facts above.
            payload = await _runtime_complete_snapshot_payload(
                provider, view_key=view, scope_key=project, user=user, event_sequence=event_sequence,
                complete_flow=view == "flow", independent_flow_financial=view == "flow",
                project_ids=selection, preferences={})
            store_view(db, org, project, view, event_sequence, _compact_runtime_payload(view, payload),
                       native_flow=view == "flow", selection=selection)


def initialize_views(db):
    db.execute("CREATE TABLE desktop_scopes(project_id TEXT PRIMARY KEY) WITHOUT ROWID")
    db.execute("CREATE TABLE desktop_reports(report_id TEXT PRIMARY KEY, created_at REAL NOT NULL, "
               "metadata TEXT NOT NULL, payload TEXT NOT NULL) WITHOUT ROWID")
    db.execute("""CREATE TABLE desktop_views(project_id TEXT, view_key TEXT, project_ids TEXT,
               manifest TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(project_id,view_key,project_ids)) WITHOUT ROWID""")


def index_report_history(source, db, org):
    """Keep public report fields and establish the owner of older organization-less rows."""
    from psycopg.rows import dict_row

    from business_api.project_grouping import project_directory_sql

    for version, kind, scope_type, scope_key, author, generated, revision, created, raw in source.execute(
        """SELECT id,report_type,scope_type,scope_key,generated_by,generated_at,revision,created_at,raw_json
           FROM cloud_report_versions WHERE org_id=%s AND coalesce(is_deleted,0)=0""", (org,)
    ):
        record = json.loads(raw or "{}")
        binding = record.get("business_report_snapshot") or {}
        identifier = binding.get("report_id") or "archived-version:" + str(version)
        summary = dict(report_id=identifier, report_type=kind, scope_type=scope_type, scope_key=scope_key,
                       title=record.get("title", ""), generated_by=author, generated_at=generated,
                       snapshot_version=str(revision), project_ids=binding.get("project_ids") or
                       ([scope_key] if scope_type == "project" and scope_key else []),
                       source_snapshot_versions=binding.get("source_snapshot_versions") or {})
        try:
            timestamp = float(created or generated or 0)
        except ValueError:
            timestamp = datetime.fromisoformat(str(created or generated)).timestamp()
        db.execute("INSERT INTO desktop_reports VALUES (?,?,?,?) ON CONFLICT(report_id) DO UPDATE "
                   "SET created_at=excluded.created_at,metadata=excluded.metadata,payload=excluded.payload "
                   "WHERE excluded.created_at>desktop_reports.created_at", (identifier, timestamp,
                   json.dumps(summary, default=str, ensure_ascii=False), json.dumps({"archived_html": record.get("html", "")})))
    if not source.execute("SELECT EXISTS (SELECT 1 FROM business_report_snapshots)").fetchone()[0]:
        return
    owners = {}
    for project, owner in source.execute(f"SELECT project_id,org_id FROM {project_directory_sql()} directory", ()):
        owners.setdefault(project, set()).add(owner)
    links = {}
    for report, owner in source.execute("""SELECT raw_json::jsonb #>> '{business_report_snapshot,report_id}',org_id
        FROM cloud_report_versions WHERE nullif(raw_json,'')::jsonb #>> '{business_report_snapshot,report_id}' IS NOT NULL"""):
        links.setdefault(report, set()).add(owner)
    with source.cursor(name="edition_report_history", row_factory=dict_row) as cur:
        cur.execute("""SELECT report_id,report_type,title,scope_type,scope_key,project_ids,generated_by,generated_at,
                       snapshot_version,source_snapshot_versions,payload,created_at FROM business_report_snapshots""")
        for item in cur:
            linked = links.get(item["report_id"], set())
            project_owners = [owners[pid] for pid in item["project_ids"] if pid in owners]
            if linked:
                location = linked.intersection(*project_owners)
            elif len(project_owners) == len(item["project_ids"]) and project_owners:
                location = set.intersection(*project_owners)
            else:
                location = set()
            if len(location) != 1:
                raise ValueError("a historical report has no unambiguous organization binding")
            if org not in location:
                continue
            created = item.pop("created_at").timestamp()
            body = item.pop("payload")
            db.execute("INSERT OR REPLACE INTO desktop_reports VALUES (?,?,?,?)", (item["report_id"], created,
                       json.dumps(item, ensure_ascii=False), json.dumps(body, ensure_ascii=False)))


def store_view(db, org, project, view, sequence, payload, *, native_flow=False, selection=()):
    from dataclasses import asdict

    from costflow.services.cloud_runtime import (
        CloudScope,
        SnapshotEnvelope,
        SnapshotManifest,
        _canonical_json_bytes,
        _verify_snapshot,
        canonical_snapshot_content_hash,
    )
    from costflow.services.cloud_view_authority import validate_view_snapshot

    schema = "snapshot_canonical.v1"
    if native_flow:
        from business_api.runtime_snapshot_transfer import (
            bind_flow_bucket_row_hash,
            bind_flow_data_revision,
        )
        from costflow.services.flow_bucket_hash import FlowBucketIndex, bundle_root_context
        from costflow.services.flow_row_store import FlowRowStore

        payload = bind_flow_data_revision(payload)
        binding = dict(revision=payload["projection_revision"], scope_key=project, view_key=view)
        index = FlowBucketIndex(bundle_root_context(binding, payload), payload["rows"])
        payload = bind_flow_bucket_row_hash(binding, payload, index.manifest())
        rows = FlowRowStore(bundle_root_context(binding, payload), payload["rows"])
        payload = {**payload, "rows": rows}
        schema, digest = rows.bucket_index.schema, rows.bucket_index.root
    else:
        digest = canonical_snapshot_content_hash(payload)
    paging = payload.get("paging") or {}
    state = payload.get("state")
    if (state not in {"ready", "verified_empty"} or payload.get("complete") is not True
            or paging.get("has_more") or paging.get("next_cursor") or paging.get("query_hash")):
        raise ValueError(f"complete publication unavailable for {view}")
    scope = CloudScope("desktop-business-export", org, project, view, selection)
    metadata = payload["presentation"]["metadata"]
    manifest = SnapshotManifest(
        scope, str(payload.get("projection_revision") or f"{view}:{sequence}:{digest[:16]}"), digest, sequence,
        content_hash_schema=schema,
        total_count=payload["total_count"], full_content_hash=paging.get("full_content_hash", ""),
        logical_hash=paging.get("logical_hash", ""), authoritative_footer=metadata.get("authoritative_footer", {}),
        state=state, presentation_contract_version=payload["presentation_contract_version"])
    envelope = SnapshotEnvelope(manifest, payload)
    _verify_snapshot(envelope, expected=manifest)
    validate_view_snapshot(envelope, expected_scope=scope)
    header = asdict(manifest)
    del header["scope"]
    data = b"".join(_canonical_json_bytes(payload))
    db.execute("INSERT INTO desktop_views VALUES (?,?,?,?,?)",
               (project, view, json.dumps(selection, separators=(",", ":")), json.dumps(header),
                gzip.compress(data, compresslevel=1, mtime=0)))


def export_database(output: Path, org: str, captured_at: datetime | None, *, connect=None) -> None:
    import psycopg

    if output.exists():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix="costflow-export-", dir=output.parent) as stage:
        candidate = Path(stage) / "business.sqlite"
        db = sqlite3.connect(candidate)
        try:
            with (connect() if connect else psycopg.connect("")) as source, edition_source_snapshot(source, org) as indexed_flow, db:
                if captured_at is None:
                    captured_at, = source.execute("SELECT transaction_timestamp()").fetchone()
                import_stream(source_records(source, org, captured_at), db, org)
                index_project_facts(db)
                asyncio.run(prepare_views(source, db, org, indexed_flow=indexed_flow))
        finally:
            db.close()
        os.link(candidate, output)


def seal_database(source: Path, target: Path, key: bytes) -> None:
    """Create a fresh sealed SQLite file; plaintext SQLite free pages never enter it."""
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    from costflow.services.business_edition_crypto import (
        FORMAT,
        content_digest,
        frame,
        key_id,
        lookup,
    )
    from costflow.services.business_edition_delta import edition_root
    from costflow.services.cloud_runtime import CLOUD_UI_VIEW_KEYS, PROJECT_FACT_VIEW_KEYS

    if target.exists():
        raise FileExistsError(target)
    cipher = AESSIV(key)
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        original.execute("BEGIN")
        org, captured, sequence, projects = original.execute("SELECT * FROM edition").fetchone()
        capture = datetime.fromisoformat(captured)
        if capture.tzinfo is None:
            raise ValueError("edition capture time requires a timezone")
        # A financial publication or a saved report can complete after its
        # triggering event. Database generations order captures independently
        # from the event cursor used by each business view.
        generation = (capture - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix="costflow-seal-") as stage:
            candidate = Path(stage) / "business.sqlite"
            with closing(sqlite3.connect(candidate)) as db, db:
                db.execute("CREATE TABLE edition_format(format TEXT NOT NULL, key_id TEXT NOT NULL, root TEXT NOT NULL, sequence INTEGER NOT NULL)")
                db.execute("CREATE TABLE entries(name BLOB PRIMARY KEY,body BLOB NOT NULL,digest BLOB NOT NULL) WITHOUT ROWID")

                def put(parts, body):
                    identity = lookup(key, *parts)
                    sealed = cipher.encrypt(zlib.compress(body, 1), [FORMAT.encode(), identity])
                    db.execute("INSERT INTO entries VALUES (?,?,?)", (identity, sealed, content_digest(key, identity, body)))

                counts = dict(original.execute("SELECT name,row_count FROM collections"))
                if set(counts) != set(BUSINESS_TABLES):
                    raise ValueError("business collections are incomplete")
                for name, count in sorted(counts.items()):
                    # Each source row has its own cryptographic boundary.
                    # Equal content keeps the same ciphertext between releases.
                    row_count = 0
                    for identity, record in original.execute(f'SELECT identity,record FROM "{name}" ORDER BY identity'):
                        row_count += 1
                        put(("row", name, identity), record.encode())
                    if row_count != count:
                        raise ValueError("business collection count changed")
                facts_count = 0
                for project, revision, digest, manifest, body in original.execute("SELECT * FROM desktop_project_facts"):
                    header = json.loads(manifest)
                    put(("facts", project), frame([revision, digest, header], gzip.decompress(body)))
                    put(("cursor", project, "project_facts", "[]"), str(header["event_sequence"]).encode())
                    facts_count += 1
                if facts_count != projects:
                    raise ValueError("business edition is missing project publications")
                required = {("__org__", view) for view in (CLOUD_UI_VIEW_KEYS | {"source_metadata", "ai_cost_analysis"})
                            if view != "cost_summary_detail"}
                native_projects = {row[0] for row in original.execute("SELECT project_id FROM desktop_project_facts")}
                directory = {row[0] for row in original.execute("SELECT project_id FROM desktop_scopes")}
                if not native_projects.issubset(directory):
                    raise ValueError("release project directory is incomplete")
                selected_views = {(view, json.dumps(selection, separators=(",", ":")))
                                  for selection in catalog_selections(original)
                                  for view in CLOUD_UI_VIEW_KEYS - {"cost_summary_detail"}}
                for project in directory:
                    views = CLOUD_UI_VIEW_KEYS - PROJECT_FACT_VIEW_KEYS if project in native_projects else CLOUD_UI_VIEW_KEYS
                    required.update((project, view) for view in views)
                view_count = 0
                for project, view, selected, manifest, body in original.execute("SELECT * FROM desktop_views"):
                    header = json.loads(manifest)
                    put(("view", project, view, selected), frame(header, gzip.decompress(body)))
                    put(("cursor", project, view, selected), str(header["event_sequence"]).encode())
                    view_count += 1
                    if project == "__org__":
                        selected_views.discard((view, selected))
                    if selected == "[]":
                        required.discard((project, view))
                if required or selected_views:
                    raise ValueError(f"business edition is missing {len(required) + len(selected_views)} required views")
                reports = []
                for report_id, metadata, payload in original.execute(
                    "SELECT report_id,metadata,payload FROM desktop_reports ORDER BY created_at DESC,report_id DESC"
                ):
                    summary = json.loads(metadata)
                    reports.append(summary)
                    put(("report", org, report_id), frame(summary, payload.encode()))
                put(("report_history", org), json.dumps(reports, ensure_ascii=False).encode())
                put(("edition", org), frame([FORMAT, sequence, projects, counts, view_count], b""))
                # Patch verification walks the identity/digest directory without
                # faulting the B-tree leaves that hold the encrypted business rows.
                db.execute("CREATE INDEX entries_content_directory ON entries(name,digest)")
                db.execute("INSERT INTO edition_format VALUES (?,?,?,?)", (FORMAT, key_id(key), edition_root(db), generation))
            os.link(candidate, target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", required=True)
    parser.add_argument("--captured-at", type=datetime.fromisoformat, required=True,
                        help="timestamp of the verified source backup, including timezone")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--master-key-file", type=Path, required=True,
                        help="private build input, the same binary secret provisioned on the business API")
    parser.add_argument("--update-from", type=Path, help="sealed edition used by existing desktops")
    parser.add_argument("--publication", type=Path, help="authenticated patch directory for existing desktops")
    args = parser.parse_args()
    if bool(args.update_from) != bool(args.publication):
        parser.error("--update-from and --publication must be used together")
    from costflow.services.business_edition_crypto import org_key

    key = org_key(args.master_key_file.read_bytes(), args.org)
    with tempfile.TemporaryDirectory(prefix="costflow-private-", dir=args.output.parent) as stage:
        private_source = Path(stage) / "source.sqlite"
        export_database(private_source, args.org, args.captured_at)
        seal_database(private_source, args.output, key)
    if args.update_from:
        from scripts.publish_business_edition_patch import publish_patch

        print(json.dumps(publish_patch(args.update_from, args.output, args.publication, key)))


if __name__ == "__main__":
    main()

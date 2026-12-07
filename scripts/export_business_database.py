"""Export an organization business database from one read-only PostgreSQL snapshot.

Build from an isolated restored database or read replica using libpq connection
settings. All business rows and desktop views share a repeatable-read transaction.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import zlib
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from itertools import groupby
from pathlib import Path

from business_api.desktop_business_views import edition_read_model_provider, verified_view
from business_api.desktop_reports import index_report_history
from costflow.services.business_collections import (
    BUSINESS_TABLES,
    bucket_for,
    configure_record_encoding,
    directory_bytes,
    directory_hash,
)
from costflow.services.business_edition_crypto import (
    VIEW_DICTIONARY,
    VIEW_DICTIONARY_LIMIT,
    VIEW_PREFIX,
    frame,
)


def source_records(source, org: str, captured_at: datetime):
    from psycopg import sql

    configure_record_encoding(source)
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
    from costflow.services.business_collections import catalog_membership

    return catalog_membership(json.loads(gzip.decompress(row[0]))["rows"])[1]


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


def store_view(db, org, project, view, sequence, payload, *, native_flow=False, selection=()):
    from dataclasses import asdict

    from costflow.services.cloud_runtime import _canonical_json_bytes

    envelope = verified_view(org, project, view, sequence, payload, native_flow=native_flow, selection=selection)
    manifest, payload = envelope.manifest, envelope.payload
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


def _seal_rows(source, table, put, buckets):
    from costflow.services.business_edition_crypto import (
        FINANCIAL_HISTORY,
        HISTORY_PAGE,
        financial_history_page,
    )

    if table == FINANCIAL_HISTORY:
        source.create_function("financial_history_page", 1, financial_history_page, deterministic=True)
        query = f'SELECT financial_history_page(identity) AS page,identity,record FROM "{table}" ORDER BY page,identity'
    else:
        query = f'SELECT NULL,identity,record FROM "{table}" ORDER BY identity'
    rows = source.execute(query)
    count = 0
    for page, members in groupby(rows, key=lambda row: row[0]):
        packed = {}
        for _, identity, record in members:
            raw = record.encode()
            buckets[bucket_for(identity)][identity] = hashlib.sha256(raw).hexdigest()
            if page is None:
                put(("row", table, identity), raw)
            else:
                packed[identity] = record
            count += 1
        if packed:
            put((HISTORY_PAGE, page), directory_bytes(packed))
    return count


class _ViewEncoder:
    """Write individually readable snapshots, sharing repeated bytes inside one organization's edition."""

    def __init__(self, source, put):
        self.source = source
        self.put = put
        self.references = {}
        self.stored = set()
        try:
            from compression import zstd
        except ImportError:
            zstd = None
        self.zstd = zstd

    def _reference(self, view):
        if view not in self.references:
            row = self.source.execute(
                "SELECT manifest,payload FROM desktop_views WHERE view_key=? AND project_ids='[]' "
                "AND project_id<>'__org__' ORDER BY project_id LIMIT 1", (view,),
            ).fetchone()
            reference = None
            if row is not None:
                header = frame(json.loads(row[0]), b"")[:VIEW_DICTIONARY_LIMIT]
                with gzip.GzipFile(fileobj=io.BytesIO(row[1])) as stream:
                    sample = header + stream.read(VIEW_DICTIONARY_LIMIT - len(header))
                digest = hashlib.sha256(sample).digest()
                compressed = self.zstd.compress(sample, level=7)
                dictionary = self.zstd.ZstdDict(sample, is_raw=True).as_digested_dict
                reference = (digest, sample, compressed, dictionary)
            self.references[view] = reference
        return self.references[view]

    def write(self, parts, raw):
        legacy = zlib.compress(raw, 1)
        if self.zstd is None:
            return self.put(parts, raw, legacy)
        independent = self.zstd.compress(raw, level=5)
        encoded = min((legacy, independent), key=len)
        reference = self._reference(parts[2])
        if reference is not None:
            digest, sample, compressed, dictionary = reference
            # On a first read the client needs both frames. Keep small views
            # independent if sharing would increase the bytes read from disk.
            if len(compressed) + len(VIEW_PREFIX) + len(digest) + 16 < len(legacy):
                shared = VIEW_PREFIX + digest + self.zstd.compress(raw, level=5, zstd_dict=dictionary)
                if len(shared) < len(encoded) and len(shared) + len(compressed) + 16 < len(legacy):
                    if digest not in self.stored:
                        self.put((VIEW_DICTIONARY, digest.hex()), sample, compressed)
                        self.stored.add(digest)
                    encoded = shared
        return self.put(parts, raw, encoded)


def seal_database(source: Path, target: Path, key: bytes) -> None:
    """Create a fresh sealed SQLite file; plaintext SQLite free pages never enter it."""
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV

    from costflow.services.business_edition_crypto import (
        PAGED_FORMAT,
        SHARED_VIEW_FORMAT,
        create_view_dictionary_table,
        edition_root,
        key_id,
        sealed_entry,
    )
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

                def put(parts, body, encoded=None):
                    entry = sealed_entry(cipher, key, parts, body, encoded)
                    if parts[0] == VIEW_DICTIONARY:
                        db.execute("INSERT INTO view_dictionaries VALUES (?,?,?)", entry)
                    else:
                        db.execute("INSERT INTO entries VALUES (?,?,?)", entry)
                    return entry[2]

                counts = dict(original.execute("SELECT name,row_count FROM collections"))
                if set(counts) != set(BUSINESS_TABLES):
                    raise ValueError("business collections are incomplete")
                for name, count in sorted(counts.items()):
                    buckets = [{} for _ in range(256)]
                    row_count = _seal_rows(original, name, put, buckets)
                    for number, entries in enumerate(buckets):
                        if entries:
                            put(("record_directory", name, str(number)), directory_bytes(entries))
                    put(("record_roots", name), directory_bytes([directory_hash(entries) for entries in buckets]))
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
                view_encoder = _ViewEncoder(original, put)
                if view_encoder.zstd is not None:
                    create_view_dictionary_table(db)
                for project, view, selected, manifest, body in original.execute("SELECT * FROM desktop_views"):
                    header = json.loads(manifest)
                    data = gzip.decompress(body)
                    source_digest = view_encoder.write(("view", project, view, selected), frame(header, data))
                    if (project == "__org__" and view == "flow"
                            and header.get("content_hash_schema") == "flow_bucket_root.v1"
                            and header["total_count"] > 1000):
                        from costflow.services.cloud_runtime import CloudScope
                        from scripts.prepare_edition_flow_display import prepare

                        scope = CloudScope("edition", org, project, view, tuple(json.loads(selected)))
                        prepare(put, scope, selected, header, data, source_digest)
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
                format_id = SHARED_VIEW_FORMAT if view_encoder.zstd is not None else PAGED_FORMAT
                put(("edition", org), frame([PAGED_FORMAT, sequence, projects, counts, view_count], b""))
                # Patch verification walks the identity/digest directory without
                # faulting the B-tree leaves that hold the encrypted business rows.
                db.execute("CREATE INDEX entries_content_directory ON entries(name,digest)")
                db.execute("INSERT INTO edition_format VALUES (?,?,?,?)", (format_id, key_id(key), edition_root(db), generation))
            os.link(candidate, target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", required=True)
    parser.add_argument("--captured-at", type=datetime.fromisoformat, required=True,
                        help="timestamp of the verified source backup, including timezone")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--master-key-file", type=Path, required=True,
                        help="private build input, the same binary secret provisioned on the business API")
    args = parser.parse_args()
    from costflow.services.business_edition_crypto import org_key

    key = org_key(args.master_key_file.read_bytes(), args.org)
    with tempfile.TemporaryDirectory(prefix="costflow-private-", dir=args.output.parent) as stage:
        private_source = Path(stage) / "source.sqlite"
        export_database(private_source, args.org, args.captured_at)
        seal_database(private_source, args.output, key)


if __name__ == "__main__":
    main()

"""Read actual business rows from PostgreSQL for the installed organization database."""

import asyncio
import base64
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from costflow.services.business_collections import (
    BUSINESS_TABLES,
    configure_record_encoding,
    directory_bytes,
)
from costflow.services.snapshot_parts import BATCH, index_payload

from .file_imports import ORG_ID
from .models import UserContext
from .runtime_snapshot_cache import RuntimeSnapshotCache
from .runtime_snapshot_parts import Digest


class RecordRead(BaseModel):
    operation: str
    row_blocks: bool = False
    known_parts: list[Digest] | None = Field(default=None, max_length=BATCH)
    table: str = ""
    state: Digest | None = None
    bucket: int = Field(default=0, ge=0, le=255)
    identities: list[str] = Field(default_factory=list, max_length=32)
    root: Digest | None = None
    verify: dict[str, Digest] = Field(default_factory=dict, max_length=len(BUSINESS_TABLES) + 1)
    base: Digest | None = None
    parts: list[Digest] = Field(default_factory=list, max_length=BATCH)


def _state(cur):
    cur.execute(
        """SELECT s.relname, json_build_array(s.relid,c.relfilenode,pg_postmaster_start_time(),
                d.stats_reset,s.n_tup_ins,s.n_tup_upd,s.n_tup_del)::text
            FROM pg_stat_all_tables s JOIN pg_class c ON c.oid=s.relid
            JOIN pg_stat_database d ON d.datname=current_database()
            WHERE s.schemaname='public' AND s.relname=ANY(%s) AND current_setting('track_counts')='on'""",
        ([*BUSINESS_TABLES, "business_report_snapshots"],),
    )
    values = {name: hashlib.sha256(value.encode()).hexdigest() for name, value in cur}
    if values.keys() != {*BUSINESS_TABLES, "business_report_snapshots"}:
        raise HTTPException(503, detail={"code": "business_record_directory_unavailable"})
    # Organization bindings for historical reports use both the saved versions
    # and the native project directory. Recheck when any of those inputs change.
    values["report_history"] = hashlib.sha256(
        directory_bytes(
            [
                values.pop("business_report_snapshots"),
                *(
                    values[t]
                    for t in (
                        "cloud_report_versions",
                        "cloud_project_master",
                        "business_flow_projection_leaf_rows",
                        "source_transactions",
                    )
                ),
            ]
        )
    ).hexdigest()
    return values


def _select(cur, item, org):
    from psycopg import sql

    cur.execute(
        """SELECT a.attname FROM pg_index i CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY k(n,p)
              JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.n
              WHERE i.indrelid=to_regclass(%s) AND i.indisprimary ORDER BY k.p""",
        ("public." + item.table,),
    )
    names = [name for (name,) in cur]
    if not names:
        raise HTTPException(503, detail={"code": "business_record_identity_unavailable"})
    columns = sql.SQL(",").join(sql.Identifier("r", name) for name in names)
    source = sql.Identifier("public", item.table)
    selector = sql.SQL("json_build_array({})::text").format(columns)
    if item.operation == "rows":
        identities = [json.loads(x) for x in item.identities]
        if not identities or any(
            not isinstance(k, list)
            or len(k) != len(names)
            or any(type(v) not in (str, int) for v in k)
            for k in identities
        ):
            raise ValueError("invalid business record identity")
        tuples = sql.SQL(",").join(
            sql.SQL("({})").format(sql.SQL(",").join(sql.Placeholder() for _ in k))
            for k in identities
        )
        cur.execute(
            sql.SQL(
                "SELECT {},row_to_json(r)::text FROM {} r WHERE r.org_id=%s AND ({}) IN ({})"
            ).format(selector, source, columns, tuples),
            (org, *(v for k in identities for v in k)),
        )
        return dict(cur)
    base = sql.SQL("""SELECT {key} AS identity, get_byte(sha256(convert_to({key},'UTF8')),0) AS bucket,
                   encode(sha256(convert_to(row_to_json(r)::text,'UTF8')),'hex') AS digest
                   FROM {source} r WHERE r.org_id=%s""").format(key=selector, source=source)
    if item.operation == "roots":
        cur.execute(
            sql.SQL("""SELECT bucket, encode(sha256(convert_to(string_agg(
                    encode(sha256(convert_to(identity,'UTF8')),'hex')||digest,'' ORDER BY identity COLLATE "C"),'UTF8')),'hex')
                    FROM ({}) records GROUP BY bucket""").format(base),
            (org,),
        )
        roots = [hashlib.sha256(b"").hexdigest()] * 256
        for bucket, digest in cur:
            roots[bucket] = digest
        return roots
    cur.execute(
        sql.SQL("SELECT identity,digest FROM ({}) records WHERE bucket=%s").format(base),
        (org, item.bucket),
    )
    return dict(cur)


def read_postgres(pool, item, org):
    from psycopg.rows import tuple_row

    with pool.connection() as pg, pg.transaction(), pg.cursor(row_factory=tuple_row) as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        configure_record_encoding(cur)
        states = _state(cur)
        if item.operation == "state":
            return states
        if item.operation == "verify":
            for table, expected in item.verify.items():
                if table == "report_history":
                    from .desktop_reports import current_reports

                    actual_root, _ = index_payload(current_reports(pg, org))
                    if actual_root != expected:
                        raise HTTPException(409, detail={"code": "business_record_state_changed"})
                    continue
                actual = _select(
                    cur, item.model_copy(update={"operation": "roots", "table": table}), org
                )
                if hashlib.sha256(directory_bytes(actual)).hexdigest() != expected:
                    raise HTTPException(409, detail={"code": "business_record_state_changed"})
            return states
        if item.operation == "reports":
            if item.state != states["report_history"]:
                raise HTTPException(409, detail={"code": "business_record_state_changed"})
            from .desktop_reports import current_reports

            return current_reports(pg, org)
        if item.state != states[item.table]:
            raise HTTPException(409, detail={"code": "business_record_state_changed"})
        return _select(cur, item, org)


def create_record_router(require_user):
    router = APIRouter()
    verification = asyncio.Lock()
    catalogs = RuntimeSnapshotCache(max_entries=len(BUSINESS_TABLES) * 2, max_bytes=8 * 1024 * 1024)

    @router.post("/runtime/business-edition/records")
    async def records(
        item: RecordRead, request: Request, user: UserContext = Depends(require_user)
    ):
        if user.org_id != ORG_ID:
            raise HTTPException(403, detail={"code": "business_record_organization_mismatch"})
        if (
            item.operation not in {"reports", "verify", "state", "roots", "directory", "rows"}
            or (
                item.operation not in {"verify", "state", "reports"}
                and (item.table not in BUSINESS_TABLES or not item.state)
            )
            or (
                bool(item.verify) != (item.operation == "verify")
                or not item.verify.keys() <= {*BUSINESS_TABLES, "report_history"}
            )
            or (item.base is not None and item.operation not in {"state", "roots"})
            or (item.operation == "reports" and (item.table or not item.state))
            or (item.parts and item.operation not in {"reports", "directory", "rows"})
            or bool(item.identities) != (item.operation == "rows")
            or any(len(key) > 4096 for key in item.identities)
            or bool(item.root) != bool(item.parts)
        ):
            raise HTTPException(400, detail={"code": "invalid_business_record_request"})
        provider = request.app.state.read_model_provider
        if getattr(provider, "_org_id", None) != user.org_id or not callable(
            getattr(provider, "_connection_pool", None)
        ):
            raise HTTPException(503, detail={"code": "business_record_source_unavailable"})
        headers = {"Cache-Control": "private, no-store"}

        def load():
            return read_postgres(provider._connection_pool(), item, user.org_id)

        if item.operation == "verify":
            if verification.locked():
                raise HTTPException(503, detail={"code": "business_record_verification_busy"})
            async with verification:
                return JSONResponse({"tables": await run_in_threadpool(load)}, headers=headers)
        if item.operation == "state":
            states = await run_in_threadpool(load)
            digest = hashlib.sha256(directory_bytes(states)).hexdigest()
            return JSONResponse(
                {"digest": digest} if digest == item.base else {"tables": states}, headers=headers
            )
        blocks = item.row_blocks and item.operation in {"directory", "rows"}
        identity = (
            "business-record", blocks,
            user.org_id,
            item.table,
            item.state,
            item.operation,
            item.bucket,
            tuple(item.identities),
        )

        async def build():
            rows = await run_in_threadpool(load)
            if item.operation == "roots":
                return (
                    {"roots": rows, "digest": hashlib.sha256(directory_bytes(rows)).hexdigest()},
                    item.state,
                    "",
                    "",
                )
            root, nodes = await run_in_threadpool(index_payload, rows, blocks=blocks)
            return {"root": root, "nodes": nodes}, item.state, "", ""

        try:
            cache = (
                catalogs if item.operation == "roots" else request.app.state.runtime_snapshot_cache
            )
            wrapped, _, _, _ = await cache.get_or_load(identity, build, use="background_records")
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, detail={"code": "invalid_business_record_identity"}) from exc
        if item.operation == "roots":
            result = {"digest": item.base} if item.base == wrapped["digest"] else wrapped
            return JSONResponse(result, headers=headers)
        if item.root and item.root != wrapped["root"]:
            raise HTTPException(409, detail={"code": "business_record_state_changed"})
        try:
            parts = {
                key: base64.b64encode(wrapped["nodes"][bytes.fromhex(key)]).decode("ascii")
                for key in item.parts
            }
        except KeyError as exc:
            raise HTTPException(404, detail={"code": "business_record_part_missing"}) from exc
        response = {"root": wrapped["root"], "parts": parts}
        if blocks and not item.root:
            response["part_encoding"] = "row_blocks.v2"
            if item.known_parts is not None and len(wrapped["nodes"]) <= BATCH:
                # The caller already knows its base. Inline only missing content from
                # this exact authorized batch; a larger result uses the bounded reader.
                known = {bytes.fromhex(h) for h in item.known_parts}
                missing = [(key, value) for key, value in wrapped["nodes"].items() if key not in known]
                if sum(len(value) for _, value in missing) <= 256 * 1024:
                    response["parts"] = {key.hex(): base64.b64encode(value).decode("ascii") for key, value in missing}
        return JSONResponse(response, headers=headers)

    return router

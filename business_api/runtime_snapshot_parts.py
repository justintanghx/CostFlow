"""Authenticated reads of missing bytes from the existing cloud projection."""
import asyncio
import base64
import gzip
import json
import sqlite3
import weakref
import zlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, StringConstraints

from costflow.services.snapshot_parts import BATCH, index_payload

from .deferred_project_publication import financial_generation_read_scope
from .file_imports import ORG_ID
from .models import UserContext
from .read_models import ReadModelUnavailable
from .runtime_snapshot_transfer import PAYLOAD_GZIP_KEY, accepts_gzip

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class PartRequest(BaseModel):
    wait_seconds: int | None = Field(default=None, ge=1, le=20)
    root: Digest | None = None
    parts: list[Digest] = Field(default_factory=list, max_length=BATCH)


class _DiskParts:
    """A private temporary database whose lifetime matches the retained publication."""

    block_size = 65536

    def __init__(self):
        self.db = sqlite3.connect("", check_same_thread=False)
        self._close = weakref.finalize(self, self.db.close)
        self.db.execute("PRAGMA journal_mode=OFF")
        self.db.execute("PRAGMA cache_size=-2048")
        self.db.execute("CREATE TABLE parts(digest BLOB PRIMARY KEY, position INTEGER NOT NULL) WITHOUT ROWID")
        self.db.execute("CREATE TABLE blocks(id INTEGER PRIMARY KEY, content BLOB NOT NULL)")
        self.block = bytearray()
        self.block_id = 0
        self.size = 0

    def setdefault(self, digest, content):
        # Neighbouring wire fragments share field names and values. Compress
        # them together while preserving every individual content digest.
        if len(self.block) + len(content) + 2 > self.block_size:
            self._flush_block()
        position = self.block_id * self.block_size + len(self.block)
        added = self.db.execute("INSERT OR IGNORE INTO parts VALUES (?,?)", (digest, position))
        if added.rowcount:
            self.block.extend(len(content).to_bytes(2, "big"))
            self.block.extend(content)

    def _flush_block(self):
        if self.block:
            self.db.execute("INSERT INTO blocks VALUES (?,?)", (self.block_id, zlib.compress(self.block)))
            self.block_id += 1
            self.block.clear()

    def finish(self):
        self._flush_block()
        self.db.commit()
        self.size = self.db.execute("PRAGMA page_size").fetchone()[0] * self.db.execute("PRAGMA page_count").fetchone()[0]

    def __sizeof__(self):
        # Charge the actual temporary disk allocation to the existing bounded
        # cache so large transfers cannot accumulate unlimited temporary files.
        return object.__sizeof__(self) + self.size

    def __getitem__(self, digest):
        return self.get_many([digest])[digest]

    def get_many(self, digests):
        blocks = {}
        result = {}
        for digest in digests:
            row = self.db.execute("SELECT position FROM parts WHERE digest=?", (digest,)).fetchone()
            if row is None:
                raise KeyError(digest)
            block_id, offset = divmod(row[0], self.block_size)
            if block_id not in blocks:
                packed = self.db.execute("SELECT content FROM blocks WHERE id=?", (block_id,)).fetchone()
                blocks[block_id] = zlib.decompress(packed[0])
            block = blocks[block_id]
            length = int.from_bytes(block[offset:offset + 2], "big")
            result[digest] = block[offset + 2:offset + 2 + length]
        return result


def _encoded_parts(nodes, keys):
    if isinstance(nodes, _DiskParts):
        nodes = nodes.get_many(bytes.fromhex(key) for key in keys)
    return {key: base64.b64encode(nodes[bytes.fromhex(key)]).decode("ascii") for key in keys}


def _index(snapshot, view, scope, sequence, *, blocks=False):
    payload, content_hash, revision, _ = snapshot
    metadata = payload
    if PAYLOAD_GZIP_KEY in payload:
        payload = {**json.loads(gzip.decompress(payload[PAYLOAD_GZIP_KEY])), "preferences": payload.get("preferences", {})}
    if metadata.get("state") not in {"verified_empty", "ready"}:
        raise ReadModelUnavailable("cloud publication is pending")
    paging = payload.get("paging") or {}
    schema = "flow_bucket_root.v1" if view == "flow" else "snapshot_canonical.v1"
    if view == "project_facts" and (payload.get("bucket_manifest") or {}).get("root") == content_hash:
        schema = "project_bucket_root.v2"
    manifest = dict(view_key=view, scope_key=scope, event_sequence=sequence, revision=revision,
                    content_hash=content_hash, content_hash_schema=schema, state=metadata["state"],
                    presentation_contract_version=metadata["presentation_contract_version"],
                    missing_requirements=payload.get("missing_requirements", []), total_count=metadata["total_count"],
                    full_content_hash=paging.get("full_content_hash", ""), logical_hash=paging.get("logical_hash", ""),
                    next_cursor=paging.get("next_cursor", ""), preferences=payload.get("preferences", {}),
                    authoritative_footer=((payload.get("presentation") or {}).get("metadata") or {}).get("authoritative_footer", {}))
    storage = _DiskParts() if len(payload.get("rows") or ()) > 1000 else None
    root, nodes = index_payload(payload, nodes=storage, blocks=blocks)
    if storage is not None:
        storage.finish()
    return dict(root=root, nodes=nodes, manifest=manifest), content_hash, revision, ""


def create_snapshot_parts_router(require_user):
    from .app import (
        _requested_presentation_contract_version,
        _require_runtime_scope_access,
        _runtime_event_scope_keys,
        _runtime_materialized_snapshot,
    )

    router = APIRouter()

    @router.post("/runtime/snapshots/parts")
    async def read_parts(body: PartRequest, request: Request, view_key: str, scope_key: str = "__org__",
                         flow_row_hash_schema: str = "flow_row_buckets.v1",
                         source_keys: list[str] = Query(default_factory=list), project_ids: list[str] = Query(default_factory=list),
                         limit: int = Query(default=1000, ge=1, le=1000), user: UserContext = Depends(require_user)):
        deadline = asyncio.get_running_loop().time() + (body.wait_seconds or 20)
        from costflow.services.cloud_runtime import (
            CLOUD_AUTHORITY_SNAPSHOT_KEYS,
            uses_original_group_rows,
        )

        if user.org_id != ORG_ID:
            raise HTTPException(403, detail={"code": "runtime_parts_organization_mismatch"})
        if view_key not in CLOUD_AUTHORITY_SNAPSHOT_KEYS or (body.parts and not body.root):
            raise HTTPException(400, detail={"code": "invalid_runtime_parts_request"})
        blocks = request.query_params.get("part_encoding") == "row_blocks.v2"
        state = request.app.state
        scope = _require_runtime_scope_access(scope_key, user)
        provider = state.read_model_provider
        contract = _requested_presentation_contract_version(request)
        flow = view_key == "flow"
        row_schema = flow_row_hash_schema if flow else ""
        facts_schema = request.headers.get("X-CostFlow-Project-Facts", "project_facts.v3")
        try:
            keys = tuple(await _runtime_event_scope_keys(provider, scope_key=scope, user=user, project_ids=tuple(project_ids)))
            sequence = await state.change_event_store.latest_event_sequence(scope_key=scope, scope_keys=keys)
            identity = ("snapshot-parts", user.org_id, user.user_id, user.role, tuple(sorted(user.project_ids)),
                        scope, view_key, tuple(project_ids), tuple(source_keys), sequence, contract, row_schema, facts_schema, limit)
            if blocks:
                identity = (*identity, "row_blocks.v2")
            cache = state.runtime_snapshot_cache
            if uses_original_group_rows(scope, view_key) and callable(getattr(provider, "_connection_pool", None)):
                from .desktop_business_views import desktop_group_revision, desktop_group_snapshot

                source_revision = await run_in_threadpool(desktop_group_revision, provider, user, view_key)

                async def load_group():
                    snapshot = await run_in_threadpool(
                        desktop_group_snapshot, provider, user, view=view_key, scope=scope,
                        sequence=sequence, event_scopes=keys, projects=tuple(project_ids),
                        source_keys=tuple(source_keys), limit=limit, contract=contract,
                        expected_revision=source_revision, row_schema=row_schema,
                    )
                    return await run_in_threadpool(_index, snapshot, view_key, scope, sequence, blocks=blocks)

                requested = cache.get_or_load((*identity, "group", source_revision), load_group)
                try:
                    # The cache shields its shared build if this particular reader
                    # needs to return to a locally available view.
                    cached = await asyncio.wait_for(requested, body.wait_seconds)
                except TimeoutError as exc:
                    raise HTTPException(503, detail={"code": "runtime_transfer_pending"},
                                        headers={"Retry-After": "3"}) from exc
            elif flow:
                cached = cache.peek_parts(identity, body.root) if body.root else None
                if cached is None:
                    # An earlier reader is already validating the same scoped publication.
                    # Let its work finish before repeating the expensive financial checks.
                    # A completed build is still subject to the normal input fence below.
                    pending = cache.pending_parts(identity)
                    if pending is not None:
                        try:
                            async with asyncio.timeout_at(deadline):
                                await asyncio.shield(pending)
                        except TimeoutError as exc:
                            raise HTTPException(503, detail={"code": "runtime_transfer_pending"},
                                                headers={"Retry-After": "3"}) from exc
                    with financial_generation_read_scope(enabled=True):
                        cached = await _runtime_materialized_snapshot(
                            cache, provider, view_key=view_key, scope_key=scope, user=user, event_sequence=sequence,
                            event_scope_keys=keys, source_keys=tuple(source_keys), project_ids=tuple(project_ids),
                            limit=limit, presentation_contract_version=contract, complete_flow=True, flow_bundle=True,
                            flow_root=True, flow_bucket_rows=True, flow_row_hash_schema=row_schema,
                            flow_parts_identity=identity, flow_parts_blocks=blocks, flow_content_repository=state.repository,
                            project_facts_schema=facts_schema, flow_parts_deadline=deadline,
                        )
            else:
                cached = cache.peek((*identity, body.root)) if body.root else None
                if cached is None:
                    with financial_generation_read_scope(enabled=view_key == "cost_summary"):
                        snapshot = await _runtime_materialized_snapshot(cache, provider, view_key=view_key, scope_key=scope, user=user,
                            event_sequence=sequence, event_scope_keys=keys, source_keys=tuple(source_keys), project_ids=tuple(project_ids),
                            limit=limit, presentation_contract_version=contract, project_facts_schema=facts_schema)
                    result = await run_in_threadpool(_index, snapshot, view_key, scope, sequence, blocks=blocks)

                    async def retained():
                        return result

                    cached = await cache.get_or_load((*identity, result[0]["root"]), retained)
            if body.root and cached[0]["root"] != body.root:
                raise HTTPException(409, detail={"code": "runtime_parts_changed"})
        except ReadModelUnavailable as exc:
            raise HTTPException(503, detail={"code": "runtime_snapshot_pending"}) from exc
        except ValueError as exc:
            raise HTTPException(400, detail={"code": "invalid_runtime_parts_request"}) from exc
        index = cached[0]
        try:
            nodes = index["nodes"]
            if body.parts and isinstance(nodes, _DiskParts):
                parts = await run_in_threadpool(_encoded_parts, nodes, body.parts)
            else:
                parts = _encoded_parts(nodes, body.parts)
        except KeyError as exc:
            raise HTTPException(404, detail={"code": "runtime_part_missing"}) from exc
        response = {"root": index["root"], "parts": parts} if body.root else {"root": index["root"], "manifest": index["manifest"]}
        headers = {"Cache-Control": "private, no-store"}
        if blocks and not body.root:
            response["part_encoding"] = "row_blocks.v2"
        if blocks and body.parts and accepts_gzip(request.headers.get("accept-encoding", "")):
            packed = await run_in_threadpool(lambda: gzip.compress(JSONResponse(response).body, compresslevel=1))
            return Response(packed, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
        return JSONResponse(response, headers=headers)

    return router

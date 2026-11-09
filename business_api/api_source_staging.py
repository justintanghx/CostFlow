"""Internal, default-off API staging using the existing import transaction.

No HTTP route, scheduler, credential store or guessed production field mapping.
Transport and a versioned mapper are supplied by a future authorized connector.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import asdict

from psycopg.types.json import Json, Jsonb

from costflow.integrations.lark_api_capture import CaptureError, capture_table_async
from costflow.integrations.lark_api_registry import registered_sources
from costflow.services.source_delta import build_source_inventory, normalized_source_row

from .lark_source_identity import request_number
from .models import SourceDeltaCommitRequest, SourceInventoryRequest
from .source_refresh import PostgresSourceRefresh

MAX_RUN_BYTES = 250 * 1024 * 1024
MAX_PREPARED_BYTES = 8 * 1024 * 1024


def require_enabled():
    if os.environ.get("BUSINESS_API_LARK_API_SYNC_ENABLED", "0") != "1":
        raise CaptureError("api_sync_disabled")


def encoded(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def _authorize(user):
    if user.org_id != "local" or user.role not in {"admin", "super_admin"}:
        raise CaptureError("api_capture_forbidden")


def _targets(source_key):
    role = {"speed_lark": "speed", "payment_lark": "payment"}.get(source_key)
    if not role:
        raise CaptureError("api_capture_unsupported_source")
    return {
        item.source_id: item.bitable_target() for item in registered_sources() if item.role == role
    }


def _receipt(capture):
    return {
        "semantic_hash": capture.semantic_hash,
        "unique_count": capture.unique_count,
        "duplicate_count": capture.duplicate_count,
        "provider_total": capture.provider_total,
        "pages": [asdict(page) for page in capture.pages],
    }


async def admit_staged(cur, body, *, user):
    """Guard ALL existing import entry points, not just this internal coordinator."""
    if body.capture is None:
        return None
    await cur.execute("select to_regclass('business_api_capture_runs') as relation")
    if (await cur.fetchone())["relation"] is None:
        return None  # Older migration / ordinary browser refresh compatibility.
    await cur.execute(
        "select state,request_hash from business_api_capture_runs "
        "where run_id=%s and org_id=%s for update",
        (body.capture.run_id, user.org_id),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    require_enabled()
    _authorize(user)
    if row["state"] != "prepared" or row["request_hash"] != digest(body.model_dump(mode="json")):
        raise CaptureError("api_capture_not_prepared_or_changed")
    return body.capture.run_id


async def finish_staged(cur, run_id, response):
    if run_id is not None:
        require_enabled()  # Kill switch also checked at the final transaction boundary.
        await cur.execute(
            "update business_api_capture_runs set state='source_committed',result=%s,"
            "updated_at=now() where run_id=%s and state='prepared'",
            (Jsonb(response.model_dump(mode="json")), run_id),
        )
        if cur.rowcount != 1:
            raise CaptureError("api_capture_commit_state_changed")


class ApiSourceStaging:
    """Speed/Payment slice; final reports still use existing projection jobs."""

    def __init__(self, repository):
        self.repo = repository
        self.pool = repository._pool
        self.refresh = getattr(repository, "source_refresh", None)

    async def captured_sources(self, run, *, user, session_id):
        """Read a fenced run's completed tables before resuming a lost worker.

        A failed capture is terminal. Only a still-active collecting/captured run
        can skip tables whose complete manifests were committed previously.
        """
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row, _ = await self._load(cur, run, user=user, session_id=session_id, active=True)
        if row["state"] not in {"collecting", "captured"}:
            raise CaptureError("api_capture_not_resumable")
        if not set(row["manifest"]) <= set(row["definition"]["targets"]):
            raise CaptureError("api_capture_manifest_changed")
        if row["state"] == "captured" and set(row["manifest"]) != set(row["definition"]["targets"]):
            raise CaptureError("api_capture_manifest_changed")
        return frozenset(row["manifest"])

    async def _load(self, cur, run, *, user, session_id, active=False):
        _authorize(user)
        if active:
            require_enabled()
            lease = await self.refresh.require_active(
                cur,
                user=user,
                session_id=session_id,
                source_key=run["source_key"],
                run_id=run["run_id"],
            )
        else:
            lease = await self.refresh._run(cur, user.org_id, run["source_key"], run["run_id"])
            if (lease.user_id, lease.session_id) != (user.user_id, session_id):
                raise CaptureError("api_capture_owner_changed")
        await cur.execute(
            "select * from business_api_capture_runs where run_id=%s and org_id=%s"
            + (" for update" if active else ""),
            (lease.run_id, user.org_id),
        )
        row = await cur.fetchone()
        if row is None:
            raise CaptureError("api_capture_not_found")
        if active and row["definition"]["targets"] != {
            key: asdict(value) for key, value in _targets(lease.source_key).items()
        }:
            raise CaptureError("api_capture_registry_changed")
        return dict(row), lease

    async def begin(
        self, *, user, session_id, source_key, begin_key, mapper_version, schema_hashes
    ):
        require_enabled()
        _authorize(user)
        if not isinstance(self.refresh, PostgresSourceRefresh):
            raise CaptureError("api_capture_refresh_not_configured")
        targets = _targets(source_key)
        if (
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", mapper_version)
            or set(schema_hashes) != set(targets)
            or any(
                not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v)
                for v in schema_hashes.values()
            )
        ):
            raise CaptureError("api_capture_invalid_definition")
        definition = {
            "mapper_version": mapper_version,
            "schema_hashes": schema_hashes,
            "targets": {key: asdict(value) for key, value in targets.items()},
        }
        run = await self.refresh.begin(
            user=user, session_id=session_id, source_key=source_key, begin_key=begin_key
        )
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await self.refresh.require_active(
                    cur,
                    user=user,
                    session_id=session_id,
                    source_key=source_key,
                    run_id=run["run_id"],
                )
                from .api_storage_admission import admit_storage

                await admit_storage(cur, kind="capture", owner_id=str(run["run_id"]))
                await cur.execute(
                    "insert into business_api_capture_runs(run_id,org_id,definition) "
                    "values(%s,%s,%s) on conflict do nothing",
                    (run["run_id"], user.org_id, Jsonb(definition)),
                )
                row, _ = await self._load(cur, run, user=user, session_id=session_id)
                if row["definition"] != definition:
                    raise CaptureError("api_capture_definition_changed")
        return run

    async def _page(self, run, source_id, page_no, cursor, envelope, *, user, session_id):
        page = {"cursor": cursor, "envelope": envelope}
        size, sha = len(encoded(page)), digest(page)
        if size > 16 * 1024 * 1024:
            raise CaptureError("api_page_byte_limit")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row, _ = await self._load(cur, run, user=user, session_id=session_id, active=True)
                if row["state"] != "collecting" or source_id in row["manifest"]:
                    raise CaptureError("api_capture_closed")
                from .api_storage_admission import admit_storage

                await admit_storage(cur, kind="capture", owner_id=str(run["run_id"]))
                await cur.execute(
                    "select content_hash from business_api_capture_pages "
                    "where run_id=%s and source_id=%s and page_no=%s",
                    (run["run_id"], source_id, page_no),
                )
                previous = await cur.fetchone()
                if previous:
                    if previous["content_hash"] != sha:
                        raise CaptureError("api_capture_page_changed")
                    return
                await cur.execute(
                    "select coalesce(sum(byte_count),0) as size from business_api_capture_pages "
                    "where run_id=%s",
                    (run["run_id"],),
                )
                if int((await cur.fetchone())["size"]) + size > MAX_RUN_BYTES:
                    raise CaptureError("api_run_byte_limit")
                await cur.execute(
                    "insert into business_api_capture_pages(run_id,org_id,source_id,page_no,"
                    "request_cursor,envelope,content_hash,byte_count) values(%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        run["run_id"],
                        user.org_id,
                        source_id,
                        page_no,
                        cursor,
                        Json(envelope),
                        sha,
                        size,
                    ),
                )

    async def complete_observed_table(self, run, source_id, result, *, schema_hash,
                                      user, session_id):
        """Seal pages already written by the live, schema-stable collector.

        Its receipt is over the *persisted projected* envelope. Replaying those
        pages during mapping must reproduce the same receipt byte for byte.
        """
        if source_id not in _targets(run["source_key"]):
            raise CaptureError("api_capture_invalid_table_or_state")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row, _ = await self._load(cur, run, user=user, session_id=session_id,
                                          active=True)
                if (row["state"] not in {"collecting", "captured"}
                        or row["definition"]["schema_hashes"][source_id] != schema_hash):
                    raise CaptureError("api_capture_schema_or_state_changed")
                receipt = _receipt(result) | {
                    "started_at": result.started_at.isoformat(),
                    "finished_at": result.finished_at.isoformat(),
                }
                if source_id in row["manifest"]:
                    if row["manifest"][source_id] != receipt:
                        raise CaptureError("api_capture_manifest_changed")
                    return
                await cur.execute(
                    "select page_no from business_api_capture_pages "
                    "where run_id=%s and source_id=%s order by page_no",
                    (run["run_id"], source_id),
                )
                pages = [item["page_no"] for item in await cur.fetchall()]
                if pages != list(range(1, len(result.pages) + 1)):
                    raise CaptureError("api_capture_page_missing_or_changed")
                manifest = row["manifest"] | {source_id: receipt}
                state = ("captured" if set(manifest) == set(row["definition"]["targets"])
                         else "collecting")
                await cur.execute(
                    "update business_api_capture_runs set manifest=%s,state=%s,"
                    "updated_at=now() where run_id=%s",
                    (Jsonb(manifest), state, run["run_id"]),
                )

    async def capture(self, run, source_id, *, search, read_schema_hash, user, session_id):
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row, _ = await self._load(cur, run, user=user, session_id=session_id, active=True)
        if row["state"] != "collecting" or source_id not in row["definition"]["targets"]:
            raise CaptureError("api_capture_invalid_table_or_state")
        expected = row["definition"]["schema_hashes"][source_id]

        async def persist(page_no, cursor, envelope, receipt):
            from psycopg.errors import DiskFull

            from .api_storage_admission import ApiStorageUnavailable

            try:
                await self._page(run, source_id, page_no, cursor, envelope, user=user, session_id=session_id)
            except DiskFull:
                raise ApiStorageUnavailable("api_storage_backend_full") from None

        try:
            if await read_schema_hash() != expected:
                raise CaptureError("api_schema_changed")
            result = await capture_table_async(
                _targets(run["source_key"])[source_id], search, persist
            )
            if await read_schema_hash() != expected:
                raise CaptureError("api_schema_changed")
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    row, _ = await self._load(
                        cur, run, user=user, session_id=session_id, active=True
                    )
                    if row["state"] != "collecting" or source_id in row["manifest"]:
                        raise CaptureError("api_capture_closed")
                    manifest = row["manifest"] | {
                        source_id: _receipt(result)
                        | {
                            "started_at": result.started_at.isoformat(),
                            "finished_at": result.finished_at.isoformat(),
                        }
                    }
                    state = (
                        "captured"
                        if set(manifest) == set(row["definition"]["targets"])
                        else "collecting"
                    )
                    await cur.execute(
                        "update business_api_capture_runs set manifest=%s,state=%s,updated_at=now() "
                        "where run_id=%s",
                        (Jsonb(manifest), state, run["run_id"]),
                    )
            return result
        except asyncio.CancelledError:
            await self.stop(run, user=user, session_id=session_id, action="cancelled")
            raise
        except CaptureError:
            await self.stop(run, user=user, session_id=session_id, action="failed")
            raise
        except Exception:
            await self.stop(run, user=user, session_id=session_id, action="failed")
            raise CaptureError("api_capture_failed") from None

    async def stop(self, run, *, user, session_id, action="cancelled"):
        if action not in {"failed", "cancelled"}:
            raise CaptureError("api_capture_invalid_action")
        _authorize(user)
        await self.refresh.operate(
            user=user,
            session_id=session_id,
            source_key=run["source_key"],
            run_id=run["run_id"],
            action=action,
        )
        async with self.pool.connection() as conn:
            await conn.execute(
                "update business_api_capture_runs set state=%s,updated_at=now() "
                "where run_id=%s and org_id=%s and state<>'source_committed'",
                (action, run["run_id"], user.org_id),
            )
        from .api_storage_admission import complete_storage

        await complete_storage(self.pool, kind="capture", owner_id=str(run["run_id"]))

    async def prepare_pages(self, run, *, mapper, mapper_version, user, session_id, progress=None):
        from .api_paged_preparation import prepare_pages

        return await prepare_pages(self, run, mapper=mapper, mapper_version=mapper_version,
                                   user=user, session_id=session_id, progress=progress)

    async def prepare(self, run, *, mapper, mapper_version, user, session_id):
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row, lease = await self._load(
                    cur, run, user=user, session_id=session_id, active=True
                )
        if row["state"] != "captured" or row["definition"]["mapper_version"] != mapper_version:
            raise CaptureError("api_capture_incomplete_or_mapper_changed")
        rows, providers = {}, set()
        normalized_bytes = 0
        for source_id, target in _targets(lease.source_key).items():
            page_no = 0

            async def replay(url, *, params, body, source_id=source_id):
                nonlocal page_no
                page_no += 1
                async with self.pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await self._load(cur, run, user=user, session_id=session_id, active=True)
                        await cur.execute(
                            "select * from business_api_capture_pages where run_id=%s "
                            "and source_id=%s and page_no=%s",
                            (lease.run_id, source_id, page_no),
                        )
                        page = await cur.fetchone()
                if (
                    page is None
                    or page["request_cursor"] != params.get("page_token")
                    or page["content_hash"]
                    != digest({"cursor": page["request_cursor"], "envelope": page["envelope"]})
                ):
                    raise CaptureError("api_capture_page_missing_or_changed")
                return page["envelope"]

            async def normalize(page_no, cursor, envelope, receipt, target=target):
                nonlocal normalized_bytes
                for record in envelope["data"]["items"]:
                    identity = target.record_identity(record["record_id"])
                    if identity in providers:
                        continue
                    providers.add(identity)
                    value = normalized_source_row(mapper(lease.source_key, record))
                    number = str(value.get("request_no") or "").strip()
                    if (
                        not number
                        or value.get("source_key") != lease.source_key
                        or value.get("record_key") != f"{lease.source_key}:request:{request_number(number)}"
                    ):
                        raise CaptureError("api_mapping_invalid_business_identity")
                    raw = value.get("raw_json")
                    if not isinstance(raw, dict):
                        raise CaptureError("api_mapping_invalid_raw_values")
                    value["raw_json"] = raw | {
                        "__api_provider_identity": list(identity),
                        "__api_mapper_version": mapper_version,
                    }
                    key = value["record_key"]
                    if key in rows:
                        raise CaptureError("api_mapping_duplicate_business_identity")
                    normalized_bytes += len(encoded(value))
                    if normalized_bytes > MAX_PREPARED_BYTES:
                        raise CaptureError("api_prepared_byte_limit")
                    rows[key] = value

            replayed = await capture_table_async(target, replay, normalize)
            if _receipt(replayed) != {
                k: v
                for k, v in row["manifest"][source_id].items()
                if k not in {"started_at", "finished_at"}
            }:
                raise CaptureError("api_capture_manifest_changed")
        binding = {key: lease.public()[key] for key in ("run_id", "generation", "export_scope_id")}
        binding.update(
            artifact_sha256=digest({"definition": row["definition"], "manifest": row["manifest"]}),
            artifact_bytes=len(encoded(row["manifest"])),
        )
        inventory = SourceInventoryRequest(
            **(
                build_source_inventory(
                    list(rows.values()),
                    source_key=lease.source_key,
                    base_revision=lease.base_revision,
                    import_mode="incremental",
                )
                | {"capture": binding}
            )
        )
        compared = await self.repo.compare_source_inventory(
            inventory, user=user, actor_session_id=session_id
        )
        body = SourceDeltaCommitRequest(
            source_kind="source_rows",
            source_key=lease.source_key,
            base_revision=lease.base_revision,
            import_mode="incremental",
            actor_session_id=session_id,
            client_import_id=lease.public()["commit_idempotency_key"],
            idempotency_key=lease.public()["commit_idempotency_key"],
            capture=binding,
            inventory=inventory,
            inventory_hash=compared.inventory_hash,
            rows=[rows[key] for key in compared.upload_record_keys],
            preview_only=True,
        )
        preview = await self.repo.preview_source_delta(body, user=user)
        if preview.source_conflicts:
            raise CaptureError("api_capture_business_conflict")
        body = SourceDeltaCommitRequest(
            **(
                body.model_dump(mode="json")
                | {"preview_only": False, "preview_hash": preview.preview_hash}
            )
        )
        payload = body.model_dump(mode="json")
        if len(encoded(payload)) > MAX_PREPARED_BYTES:
            raise CaptureError("api_prepared_byte_limit")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                current, _ = await self._load(
                    cur, run, user=user, session_id=session_id, active=True
                )
                if current["state"] != "captured" or current["manifest"] != row["manifest"]:
                    raise CaptureError("api_capture_state_changed")
                await cur.execute(
                    "update business_api_capture_runs set state='prepared',prepared_request=%s,"
                    "request_hash=%s,updated_at=now() where run_id=%s",
                    (Json(payload), digest(payload), lease.run_id),
                )
        return {"run_id": lease.run_id, "state": "prepared", "rows": len(rows)}

    async def commit(self, run, *, user, session_id):
        from .impact import ImpactGraph
        from .models import SourceImportResponse

        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row, lease = await self._load(cur, run, user=user, session_id=session_id)
        if row["state"] == "source_committed":
            return SourceImportResponse(**row["result"])
        require_enabled()
        if row["state"] != "prepared":
            raise CaptureError("api_capture_not_prepared")
        body = SourceDeltaCommitRequest(**row["prepared_request"])
        return await self.repo.commit_source_delta(
            body,
            user=user,
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id=f"api:{lease.run_id}",
            diagnostics_id=f"api:{lease.run_id}",
        )

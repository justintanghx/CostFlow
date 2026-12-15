"""Preview/confirm lifecycle and archive safety checks for file imports."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO
from threading import BoundedSemaphore
from typing import Any
from xml.etree import ElementTree

from .postgres_pool import AsyncPostgresPool

DEFAULT_IMPORT_APPLY_LEASE_SECONDS = 300
# Dedicated advisory-lock sessions must not bypass the process connection budget.
_VALIDATION_CONNECTION_SLOTS = BoundedSemaphore(8)

STATES = frozenset({"uploaded", "validating", "awaiting_confirmation", "applying", "succeeded", "failed", "cancelled"})


@dataclass
class ImportLifecycleRun:
    run_id: str
    base_revision: int
    status: str = "uploaded"
    preview_token: str = ""
    report: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: str = ""


class ImportArchiveRejected(ValueError):
    pass


def _validate_external_relationships(
    archive: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
) -> None:
    """Allow inert web hyperlinks while rejecting external package dependencies."""

    for info in infos:
        if not info.filename.endswith(".rels"):
            continue
        try:
            root = ElementTree.fromstring(archive.read(info))
        except ElementTree.ParseError as exc:
            raise ImportArchiveRejected("invalid relationship metadata") from exc
        for relationship in root:
            target_mode = str(relationship.attrib.get("TargetMode") or "")
            if target_mode.casefold() != "external":
                continue
            relationship_type = str(relationship.attrib.get("Type") or "")
            target = str(relationship.attrib.get("Target") or "").strip()
            target_scheme = target.partition(":")[0].casefold()
            if relationship_type.endswith("/hyperlink") and target_scheme in {
                "http",
                "https",
            }:
                continue
            raise ImportArchiveRejected("external package relationships are not allowed")


_WORKSHEET_MEMBER = re.compile(r"xl/worksheets/[^/]+\.xml\Z")
_ROW_TAG = re.compile(rb"<row(?:\s|>)")
_CELL_REFERENCE = re.compile(rb'<c\s[^>]*\br="([A-Z]{1,3})\d+"')

# The archive is already bounded to 50 MiB expanded, 100,000 rows, 500 columns,
# and 50 worksheets below.  Five seconds was too short for a legitimate
# 25,000-row Speed Lark workbook on the production-equivalent container and
# rejected it before parsing.  Keep a hard wall-clock guard, but give the
# bounded inspection enough time to complete on the supported server image.
DEFAULT_ARCHIVE_INSPECTION_SECONDS = 30


def _column_number(letters: bytes) -> int:
    number = 0
    for value in letters:
        number = number * 26 + value - 64
    return number


def _worksheet_shape(
    archive: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    *,
    limits: dict[str, int],
    started_at: float,
) -> tuple[int, int, int]:
    sheet_count = 0
    rows = 0
    columns = 0
    for info in infos:
        if not _WORKSHEET_MEMBER.fullmatch(info.filename):
            continue
        sheet_count += 1
        data = archive.read(info)
        rows += len(_ROW_TAG.findall(data))
        for match in _CELL_REFERENCE.finditer(data):
            columns = max(columns, _column_number(match.group(1)))
        if sheet_count > limits["sheets"]:
            raise ImportArchiveRejected("sheet count exceeds limit")
        if rows > limits["rows"] or columns > limits["columns"]:
            raise ImportArchiveRejected("row or column limit exceeds limit")
        if time.monotonic() - started_at > limits["seconds"]:
            raise ImportArchiveRejected("archive inspection timed out")
    return sheet_count, rows, columns


class ImportLifecycleStore:
    def __init__(self) -> None:
        self.runs: dict[str, ImportLifecycleRun] = {}

    def preview(
        self,
        *,
        payload: bytes,
        base_revision: int,
        limits: dict[str, int] | None = None,
        report: dict[str, Any] | None = None,
    ) -> ImportLifecycleRun:
        run = ImportLifecycleRun(run_id=secrets.token_hex(12), base_revision=base_revision, status="validating")
        self.runs[run.run_id] = run
        try:
            run.report = (
                dict(report)
                if report is not None
                else inspect_archive(payload, limits=limits)
            )
            run.preview_token = secrets.token_urlsafe(24)
            run.status = "awaiting_confirmation"
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)
            raise
        return run

    def cancel(self, run_id: str) -> None:
        run = self.runs[run_id]
        if run.status in {"uploaded", "validating", "awaiting_confirmation"}:
            run.status = "cancelled"

    def confirm(self, *, run_id: str, token: str, base_revision: int, apply: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        run = self.runs[run_id]
        if run.status == "succeeded" and run.result is not None:
            return dict(run.result)
        if run.status == "cancelled":
            raise RuntimeError("import was cancelled before apply")
        if run.status != "awaiting_confirmation" or not secrets.compare_digest(run.preview_token, token):
            raise RuntimeError("preview confirmation token is invalid")
        if run.base_revision != base_revision:
            raise RuntimeError("base revision is stale")
        run.status = "applying"
        try:
            run.result = dict(apply())
            run.status = "succeeded"
            return dict(run.result)
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)
            raise


class ImportApplyInProgress(RuntimeError):
    """A second authenticated confirmation found an owner with a live lease."""


class PostgresImportLifecycleStore:
    """Durable lifecycle state; production composition must use this store."""

    _SELECT_COLUMNS = """
        run_id::text as run_id,
        org_id,
        user_id,
        actor_session_id,
        import_type,
        project_ids,
        idempotency_key,
        base_revision,
        file_hash,
        file_bytes,
        parser_version,
        status,
        preview_token_hash,
        preview_report,
        preview_metadata,
        upload_payload,
        parsed_state,
        result,
        error,
        apply_claim_id::text as apply_claim_id,
        apply_lease_until,
        apply_attempt_count,
        created_at,
        updated_at,
        confirmed_at,
        cancelled_at
    """

    @asynccontextmanager
    async def validation_guard(self, *, run_id: str, org_id: str, user_id: str):
        """One live validator owns this preview; process exit releases ownership.

        Use a dedicated autocommit connection, not a pooled session or a row
        lock. Cancellation remains available, and completion uses this same
        connection so a disconnected validator cannot publish after losing it.
        """
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        if not _VALIDATION_CONNECTION_SLOTS.acquire(blocking=False):
            # Existing callers return validating and can resume without opening
            # another session or waiting behind a large import.
            yield None
            return
        try:
            conn = (await self._connect(self.dsn) if self._connect is not None else
                    await AsyncConnection.connect(
                        self.dsn, autocommit=True, row_factory=dict_row,
                        connect_timeout=5, application_name="costflow-budget-validation",
                    ))
            async with conn:
                async with conn.cursor() as cur:
                    key = f"file-preview-validation:{org_id}:{user_id}:{run_id}"
                    await cur.execute(
                        "/* lifecycle:validation_guard */ "
                        "select pg_try_advisory_lock(hashtextextended(%s,0)) as acquired", (key,)
                    )
                    owned = bool((await cur.fetchone())["acquired"])
                    yield cur if owned else None
        finally:
            _VALIDATION_CONNECTION_SLOTS.release()

    @asynccontextmanager
    async def _cursor(self, validation_cursor=None):
        if validation_cursor is not None:
            yield validation_cursor
            return
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                yield cur

    async def retain_validation_input(
        self, *, run_id: str, org_id: str, user_id: str, upload_payload: bytes,
        validation_cursor,
    ) -> dict[str, Any]:
        payload = bytes(upload_payload)
        await validation_cursor.execute(
            f"""/* lifecycle:retain_validation_input */
                update file_import_runs set upload_payload=%s,updated_at=now()
                where run_id=%s and org_id=%s and user_id=%s and status='validating'
                  and confirmed_at is null and apply_attempt_count=0
                  and file_hash=%s and file_bytes=%s
                  and (coalesce(octet_length(upload_payload),0)=0 or upload_payload=%s)
                returning {self._SELECT_COLUMNS}""",
            (payload, str(run_id), str(org_id), str(user_id),
             hashlib.sha256(payload).hexdigest(), len(payload), payload),
        )
        row = await validation_cursor.fetchone()
        if row is not None:
            return self._run(row)
        current = await self.load(run_id, org_id=org_id, user_id=user_id,
                                  validation_cursor=validation_cursor)
        if current["status"] != "validating":
            return current
        raise RuntimeError("durable_import_payload_hash_mismatch")

    def __init__(
        self,
        dsn: str,
        *,
        connect: Callable[[str], Awaitable[Any]] | None = None,
        connection_pool: AsyncPostgresPool | None = None,
        lease_seconds: int = DEFAULT_IMPORT_APPLY_LEASE_SECONDS,
    ) -> None:
        if not str(dsn).strip():
            raise RuntimeError("production import lifecycle requires PostgreSQL")
        self.dsn = dsn
        self._connect = connect
        self._pool = connection_pool or AsyncPostgresPool(dsn)
        self.lease_seconds = int(lease_seconds)
        if self.lease_seconds <= 0:
            raise ValueError("import apply lease must be positive")

    async def persist_preview(
        self,
        *,
        org_id: str,
        user_id: str,
        actor_session_id: str,
        import_type: str,
        project_ids: tuple[str, ...],
        idempotency_key: str,
        base_revision: int,
        file_hash: str,
        file_bytes: int,
        parser_version: str,
        preview_token: str,
        preview_report: dict[str, Any],
        preview_metadata: dict[str, Any],
        upload_payload: bytes,
        parsed_state: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist a restart-safe preview or return the matching idempotent preview."""
        clean_org_id = str(org_id or "").strip()
        clean_user_id = str(user_id or "").strip()
        clean_import_type = str(import_type or "").strip()
        clean_key = str(idempotency_key or "").strip()
        clean_hash = str(file_hash or "").strip()
        if not all((clean_org_id, clean_user_id, clean_import_type, clean_key, clean_hash)):
            raise ValueError("preview identity and file hash are required")
        if (not str(preview_token or "") or
                (not str(actor_session_id or "").strip() and not _scheduled_preview_identity(
                    preview_metadata.get("request"), user_id=clean_user_id, import_type=clean_import_type,
                    org_id=clean_org_id, idempotency_key=clean_key))):
            raise ValueError("actor session and preview token are required")

        run_id = str(uuid.uuid4())
        token_hash = self._token_hash(preview_token)
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    /* lifecycle:insert_preview */
                    insert into file_import_runs(
                        run_id, org_id, user_id, actor_session_id, import_type,
                        project_ids, idempotency_key, base_revision, file_hash,
                        file_bytes, parser_version, status, preview_token_hash,
                        preview_report, preview_metadata, upload_payload, parsed_state
                    )
                    values (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, 'awaiting_confirmation', %s, %s, %s, %s, %s
                    )
                    on conflict (org_id, user_id, import_type, idempotency_key) do nothing
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        run_id,
                        clean_org_id,
                        clean_user_id,
                        str(actor_session_id).strip(),
                        clean_import_type,
                        self._json_param(list(project_ids)),
                        clean_key,
                        int(base_revision),
                        clean_hash,
                        int(file_bytes),
                        str(parser_version or "").strip(),
                        token_hash,
                        self._json_param(preview_report),
                        self._json_param(preview_metadata),
                        bytes(upload_payload),
                        self._json_param(parsed_state),
                    ),
                )
                row = await cur.fetchone()
                created = row is not None
                if row is None:
                    await cur.execute(
                        f"""
                        /* lifecycle:select_idempotency */
                        select {self._SELECT_COLUMNS}
                        from file_import_runs
                        where org_id = %s and user_id = %s
                          and import_type = %s and idempotency_key = %s
                        for update
                        """,
                        (clean_org_id, clean_user_id, clean_import_type, clean_key),
                    )
                    row = await cur.fetchone()
                    if row is None:
                        raise RuntimeError("idempotent preview row disappeared")
                    if not self._matches_preview(
                        row,
                        actor_session_id=str(actor_session_id).strip(),
                        project_ids=project_ids,
                        base_revision=int(base_revision),
                        file_hash=clean_hash,
                        file_bytes=int(file_bytes),
                        preview_metadata=preview_metadata,
                    ):
                        raise RuntimeError(
                            "idempotency key was already used for different preview input"
                        )
        result = self._run(row)
        result["_created"] = created
        return result

    async def reserve_preview(
        self,
        *,
        org_id: str,
        user_id: str,
        actor_session_id: str,
        import_type: str,
        project_ids: tuple[str, ...],
        idempotency_key: str,
        base_revision: int,
        file_hash: str,
        file_bytes: int,
        request_metadata: dict[str, Any],
    ) -> dict[str, Any]:
        """Reserve a queryable/cancellable identity before parsing or reconcile."""
        if not str(actor_session_id or "").strip() and not _scheduled_preview_identity(
                request_metadata, user_id=user_id, import_type=import_type,
                org_id=org_id, idempotency_key=idempotency_key):
            raise ValueError("actor session is required")
        run_id = str(uuid.uuid4())
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    /* lifecycle:reserve_preview */
                    insert into file_import_runs(
                        run_id, org_id, user_id, actor_session_id, import_type,
                        project_ids, idempotency_key, base_revision, file_hash,
                        file_bytes, parser_version, status, preview_token_hash,
                        preview_report, preview_metadata, upload_payload, parsed_state
                    )
                    values (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, 'validating', '', '{{}}'::jsonb, %s, '', '{{}}'::jsonb
                    )
                    on conflict (org_id, user_id, import_type, idempotency_key) do nothing
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        run_id, str(org_id), str(user_id), str(actor_session_id),
                        str(import_type), self._json_param(list(project_ids)),
                        str(idempotency_key), int(base_revision), str(file_hash),
                        int(file_bytes), "reserved",
                        self._json_param({"request": request_metadata}),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            existing = await self.find_idempotent_preview(
                org_id=org_id,
                user_id=user_id,
                import_type=import_type,
                idempotency_key=idempotency_key,
            )
            if existing is None:
                raise RuntimeError("reserved preview row disappeared")
            if not self._matches_reservation(
                existing,
                project_ids=project_ids,
                base_revision=int(base_revision),
                file_hash=str(file_hash),
                file_bytes=int(file_bytes),
                request_metadata=request_metadata,
            ):
                raise RuntimeError(
                    "idempotency key was already used for different preview input"
                )
            existing["_created"] = False
            return existing
        result = self._run(row)
        result["_created"] = True
        return result

    async def complete_reserved_preview(
        self,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        preview_token: str,
        parser_version: str,
        preview_report: dict[str, Any],
        preview_metadata: dict[str, Any],
        upload_payload: bytes,
        parsed_state: dict[str, Any],
        validation_cursor=None,
    ) -> dict[str, Any]:
        async with self._cursor(validation_cursor) as cur:
            await cur.execute(
                """
                /* lifecycle:complete_reserved_preview */
                update file_import_runs
                set status = 'awaiting_confirmation', preview_token_hash = %s,
                    parser_version = %s, preview_report = %s,
                    preview_metadata = %s, upload_payload = %s,
                    parsed_state = %s, updated_at = now()
                where run_id = %s and org_id = %s and user_id = %s
                  and status = 'validating'
                returning run_id::text as run_id, status, preview_report
                """,
                (
                    self._token_hash(preview_token), str(parser_version),
                    self._json_param(preview_report), self._json_param(preview_metadata),
                    bytes(upload_payload), self._json_param(parsed_state),
                    str(run_id), str(org_id), str(user_id),
                ),
            )
            row = await cur.fetchone()
        if row is None:
            current = await self.load(run_id, org_id=org_id, user_id=user_id, validation_cursor=validation_cursor)
            if str(current.get("status") or "") == "cancelled":
                return current
            raise RuntimeError("reserved import state changed before preview completion")
        return self._run(row)

    async def fail_reserved_preview(
        self, *, run_id: str, org_id: str, user_id: str, error: str, validation_cursor=None
    ) -> dict[str, Any]:
        async with self._cursor(validation_cursor) as cur:
            await cur.execute(
                f"""
                /* lifecycle:fail_reserved_preview */
                update file_import_runs
                set status = 'failed', error = %s, updated_at = now()
                where run_id = %s and org_id = %s and user_id = %s
                  and status = 'validating'
                returning {self._SELECT_COLUMNS}
                """,
                (str(error or "")[:4000], str(run_id), str(org_id), str(user_id)),
            )
            row = await cur.fetchone()
        if row is None:
            return await self.load(run_id, org_id=org_id, user_id=user_id, validation_cursor=validation_cursor)
        return self._run(row)

    async def claim_confirmation(
        self,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        token: str,
        base_revision: int,
    ) -> dict[str, Any]:
        """Atomically claim one preview; completed confirmations replay their stored result."""
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                row = await self._locked_run(cur, run_id, org_id=org_id, user_id=user_id)
                if row is None:
                    raise KeyError(run_id)
                status = str(row.get("status") or "")
                if status == "cancelled":
                    raise RuntimeError("import was cancelled before apply")
                if status == "failed":
                    raise RuntimeError("import previously failed")
                if int(row.get("base_revision") or 0) != int(base_revision):
                    raise RuntimeError("base revision is stale")
                expected_hash = str(row.get("preview_token_hash") or "")
                if not expected_hash or not secrets.compare_digest(
                    expected_hash, self._token_hash(token)
                ):
                    raise RuntimeError("preview confirmation token is invalid")
                if status == "succeeded":
                    return self._run(row)
                if status not in {"awaiting_confirmation", "applying"}:
                    raise RuntimeError("preview confirmation cannot be claimed")
                del row
                claim_id = str(uuid.uuid4())
                await cur.execute(
                    f"""
                    /* lifecycle:mark_applying */
                    update file_import_runs
                    set status = 'applying',
                        apply_claim_id = %s,
                        apply_lease_until = now() + (%s * interval '1 second'),
                        apply_attempt_count = apply_attempt_count + 1,
                        confirmed_at = coalesce(confirmed_at, now()),
                        updated_at = now()
                    where run_id = %s and org_id = %s and user_id = %s
                      and (
                        status = 'awaiting_confirmation'
                        or (
                          status = 'applying'
                          and (apply_lease_until is null or apply_lease_until <= now())
                        )
                      )
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        claim_id,
                        self.lease_seconds,
                        str(run_id),
                        str(org_id),
                        str(user_id),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            raise ImportApplyInProgress("preview confirmation has an active apply lease")
        return self._run(row)

    async def ramp_confirmation_status(self, *, run_id, org_id, user_id, token, base_revision):
        # Never reload the upload or parsed rows while following an existing
        # confirmation. Release the connection before sleeping or reauthorizing.
        async with self._cursor(None) as cur:
            await cur.execute(
                """select status,result,apply_lease_until>clock_timestamp() as live
                   from file_import_runs where run_id=%s and org_id=%s and user_id=%s
                     and import_type='source_ramp' and base_revision=%s and preview_token_hash=%s""",
                (str(run_id), org_id, user_id, base_revision, self._token_hash(token)),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("Ramp confirmation binding changed")
        return row

    async def replace_preview(
        self,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        token: str,
        base_revision: int,
        replacement_token: str,
        preview_report: dict[str, Any],
        preview_metadata: dict[str, Any],
    ) -> dict[str, Any]:
        """Atomically replace an unresolved preview with a resolved preview."""

        if not str(replacement_token or "").strip():
            raise ValueError("replacement preview token is required")
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                row = await self._locked_run(
                    cur,
                    run_id,
                    org_id=org_id,
                    user_id=user_id,
                )
                if row is None:
                    raise KeyError(run_id)
                if str(row.get("status") or "") != "awaiting_confirmation":
                    raise RuntimeError(
                        "only an awaiting import preview can be replaced"
                    )
                if int(row.get("base_revision") or 0) != int(base_revision):
                    raise RuntimeError("base revision is stale")
                expected_hash = str(row.get("preview_token_hash") or "")
                if not expected_hash or not secrets.compare_digest(
                    expected_hash,
                    self._token_hash(token),
                ):
                    raise RuntimeError("preview confirmation token is invalid")
                await cur.execute(
                    f"""
                    /* lifecycle:replace_preview */
                    update file_import_runs
                    set preview_token_hash = %s,
                        preview_report = %s,
                        preview_metadata = %s,
                        updated_at = now()
                    where run_id = %s and org_id = %s and user_id = %s
                      and status = 'awaiting_confirmation'
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        self._token_hash(replacement_token),
                        self._json_param(preview_report),
                        self._json_param(preview_metadata),
                        str(run_id),
                        str(org_id),
                        str(user_id),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            raise RuntimeError(
                "import state changed before preview replacement"
            )
        return self._run(row)

    async def renew_claim(
        self,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        claim_id: str,
    ) -> dict[str, Any]:
        """Extend only the currently authoritative apply claim."""
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    /* lifecycle:renew_apply_lease */
                    update file_import_runs
                    set apply_lease_until = clock_timestamp() + (%s * interval '1 second'),
                        updated_at = now()
                    where run_id = %s and org_id = %s and user_id = %s
                      and status = 'applying' and apply_claim_id = %s
                      and apply_lease_until > clock_timestamp()
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        self.lease_seconds,
                        str(run_id),
                        str(org_id),
                        str(user_id),
                        str(claim_id),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            raise RuntimeError("import apply claim is no longer authoritative")
        return self._run(row)

    async def mark_succeeded(
        self,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        claim_id: str,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                row = await self._locked_run(cur, run_id, org_id=org_id, user_id=user_id)
                if row is None:
                    raise KeyError(run_id)
                if row.get("status") == "succeeded":
                    return self._run(row)
                if row.get("status") != "applying":
                    raise RuntimeError("only a claimed import can succeed")
                if str(row.get("apply_claim_id") or "") != str(claim_id or ""):
                    raise RuntimeError("import apply claim is no longer authoritative")
                del row
                await cur.execute(
                    f"""
                    /* lifecycle:mark_succeeded */
                    update file_import_runs
                    set status = 'succeeded', result = %s, error = null,
                        apply_lease_until = null, updated_at = now()
                    where run_id = %s and org_id = %s and user_id = %s
                      and status = 'applying' and apply_claim_id = %s
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        self._json_param(result),
                        str(run_id),
                        str(org_id),
                        str(user_id),
                        str(claim_id),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            raise RuntimeError("claimed import state changed before success")
        return self._run(row)

    async def require_active_claim_in_transaction(
        self, cur, *, run_id: str, org_id: str, user_id: str, claim_id: str,
        require_live: bool = True,
    ) -> None:
        """Fence a business write without loading its large immutable preview again."""
        await cur.execute(
            "/* lifecycle:require_active_claim */ select status,apply_claim_id::text as claim_id,"
            "apply_lease_until > clock_timestamp() as lease_live from file_import_runs "
            "where run_id=%s and org_id=%s and user_id=%s for update",
            (str(run_id), str(org_id), str(user_id)),
        )
        row = await cur.fetchone()
        if (row is None or row["status"] != "applying" or not claim_id
                or row["claim_id"] != str(claim_id)
                or (require_live and row["lease_live"] is not True)):
            raise RuntimeError("import apply claim is no longer authoritative")

    async def successful_claim_result(
        self, *, run_id: str, org_id: str, user_id: str, claim_id: str,
    ) -> dict[str, Any] | None:
        """Reconcile lost acknowledgement without loading the immutable upload."""
        async with self._cursor() as cur:
            await cur.execute(
                "/* lifecycle:successful_claim_result */ select result from file_import_runs "
                "where run_id=%s and org_id=%s and user_id=%s and apply_claim_id=%s "
                "and status='succeeded' and result is not null",
                (str(run_id), str(org_id), str(user_id), str(claim_id)),
            )
            row = await cur.fetchone()
        return dict(row["result"]) if row else None

    async def mark_succeeded_in_transaction(
        self,
        cur,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        claim_id: str,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist success on the caller's cursor; the caller owns commit/rollback."""
        row = await self._locked_run(cur, run_id, org_id=org_id, user_id=user_id)
        if row is None:
            raise KeyError(run_id)
        if row.get("status") == "succeeded":
            return self._run(row)
        if row.get("status") != "applying":
            raise RuntimeError("only a claimed import can succeed")
        if str(row.get("apply_claim_id") or "") != str(claim_id or ""):
            raise RuntimeError("import apply claim is no longer authoritative")
        del row
        await cur.execute(
            f"""
            /* lifecycle:mark_succeeded */
            update file_import_runs
            set status = 'succeeded', result = %s, error = null,
                apply_lease_until = null, updated_at = now()
            where run_id = %s and org_id = %s and user_id = %s
              and status = 'applying' and apply_claim_id = %s
            returning {self._SELECT_COLUMNS}
            """,
            (
                self._json_param(result),
                str(run_id),
                str(org_id),
                str(user_id),
                str(claim_id),
            ),
        )
        row = await cur.fetchone()
        if row is None:
            raise RuntimeError("claimed import state changed before success")
        return self._run(row)


    async def cancel(self, run_id: str, *, org_id: str, user_id: str) -> dict[str, Any]:
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                row = await self._locked_run(cur, run_id, org_id=org_id, user_id=user_id)
                if row is None:
                    raise KeyError(run_id)
                status = str(row.get("status") or "")
                if status in {"cancelled", "succeeded", "failed"}:
                    return self._run(row)
                if status == "applying":
                    raise RuntimeError("claimed import cannot be cancelled")
                await cur.execute(
                    f"""
                    /* lifecycle:mark_cancelled */
                    update file_import_runs
                    set status = 'cancelled', cancelled_at = now(), updated_at = now()
                    where run_id = %s and org_id = %s and user_id = %s
                      and status in ('uploaded', 'validating', 'awaiting_confirmation')
                    returning {self._SELECT_COLUMNS}
                    """,
                    (str(run_id), str(org_id), str(user_id)),
                )
                row = await cur.fetchone()
        if row is None:
            raise RuntimeError("import state changed before cancellation")
        return self._run(row)

    async def mark_failed(
        self,
        *,
        run_id: str,
        org_id: str,
        user_id: str,
        claim_id: str,
        error: str,
    ) -> dict[str, Any]:
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                row = await self._locked_run(cur, run_id, org_id=org_id, user_id=user_id)
                if row is None:
                    raise KeyError(run_id)
                if row.get("status") in {"failed", "succeeded", "cancelled"}:
                    return self._run(row)
                if row.get("status") != "applying":
                    raise RuntimeError("only a claimed import can fail")
                if str(row.get("apply_claim_id") or "") != str(claim_id or ""):
                    raise RuntimeError("import apply claim is no longer authoritative")
                del row
                await cur.execute(
                    f"""
                    /* lifecycle:mark_failed */
                    update file_import_runs
                    set status = 'failed', error = %s,
                        apply_lease_until = null, updated_at = now()
                    where run_id = %s and org_id = %s and user_id = %s
                      and status = 'applying' and apply_claim_id = %s
                      and apply_lease_until > clock_timestamp()
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        str(error or "")[:4000],
                        str(run_id),
                        str(org_id),
                        str(user_id),
                        str(claim_id),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            raise RuntimeError("import state changed before failure was recorded")
        return self._run(row)

    async def load(self, run_id: str, *, org_id: str, user_id: str, validation_cursor=None) -> dict[str, Any]:
        async with self._cursor(validation_cursor) as cur:
            await cur.execute(
                f"""
                /* lifecycle:select_run */
                select {self._SELECT_COLUMNS}
                from file_import_runs
                where run_id = %s and org_id = %s and user_id = %s
                """,
                (str(run_id), str(org_id), str(user_id)),
            )
            row = await cur.fetchone()
        if row is None:
            raise KeyError(run_id)
        return self._run(row)

    async def has_unresolved_prior_import(self, *, org_id, user_id, import_type, idempotency_key):
        """An uncertain older apply freezes a source across dates and new keys."""
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "/* lifecycle:unresolved_prior */ select exists(select 1 from file_import_runs "
                    "where org_id=%s and user_id=%s and import_type=%s and idempotency_key<>%s "
                    "and status in ('validating','applying')) as unresolved",
                    (org_id, user_id, import_type, idempotency_key))
                return (await cur.fetchone())["unresolved"] is True


    async def find_idempotent_preview(
        self, *, org_id: str, user_id: str, import_type: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    /* lifecycle:select_idempotency_read */
                    select {self._SELECT_COLUMNS}
                    from file_import_runs
                    where org_id = %s and user_id = %s
                      and import_type = %s and idempotency_key = %s
                    """,
                    (
                        str(org_id),
                        str(user_id),
                        str(import_type),
                        str(idempotency_key),
                    ),
                )
                row = await cur.fetchone()
        return self._run(row) if row is not None else None

    async def resume_preview(
        self,
        *,
        org_id: str,
        user_id: str,
        import_type: str,
        idempotency_key: str,
        replacement_token: str,
        allow_expired_apply: bool = False,
    ) -> dict[str, Any]:
        """Rotate the secret for an owned pending preview without recomputation."""
        if not str(replacement_token or "").strip():
            raise ValueError("replacement preview token is required")
        if type(allow_expired_apply) is not bool:
            raise ValueError("expired apply recovery flag is invalid")
        status_predicate = "status = 'awaiting_confirmation'"
        if allow_expired_apply:
            status_predicate = "(status = 'awaiting_confirmation' or (status = 'applying' " \
                "and result is null and error is null and confirmed_at is not null " \
                "and preview_token_hash is not null and preview_token_hash<>'' " \
                "and apply_claim_id is not null and apply_lease_until <= now()))"
        conn = await self._connection()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    /* lifecycle:resume_idempotency */
                    update file_import_runs
                    set preview_token_hash = %s, updated_at = now()
                    where org_id = %s and user_id = %s
                      and import_type = %s and idempotency_key = %s
                      and {status_predicate}
                    returning {self._SELECT_COLUMNS}
                    """,
                    (
                        self._token_hash(replacement_token), str(org_id),
                        str(user_id), str(import_type), str(idempotency_key),
                    ),
                )
                row = await cur.fetchone()
        if row is None:
            existing = await self.find_idempotent_preview(
                org_id=org_id,
                user_id=user_id,
                import_type=import_type,
                idempotency_key=idempotency_key,
            )
            if existing is None:
                raise KeyError(idempotency_key)
            return existing
        return self._run(row)

    async def cancel_idempotent_preview(
        self, *, org_id: str, user_id: str, import_type: str, idempotency_key: str
    ) -> dict[str, Any]:
        existing = await self.find_idempotent_preview(
            org_id=org_id,
            user_id=user_id,
            import_type=import_type,
            idempotency_key=idempotency_key,
        )
        if existing is None:
            raise KeyError(idempotency_key)
        return await self.cancel(
            str(existing["run_id"]), org_id=org_id, user_id=user_id
        )

    async def _connection(self):
        if self._connect is not None:
            return await self._connect(self.dsn)
        return await self._pool.acquire()

    def _json_param(self, value: Any) -> Any:
        if self._connect is not None:
            return value
        from psycopg.types.json import Jsonb

        return Jsonb(value)

    async def _locked_run(self, cur, run_id: str, *, org_id: str, user_id: str):
        await cur.execute(
            f"""
            /* lifecycle:select_run_for_update */
            select {self._SELECT_COLUMNS}
            from file_import_runs
            where run_id = %s and org_id = %s and user_id = %s
            for update
            """,
            (str(run_id), str(org_id), str(user_id)),
        )
        return await cur.fetchone()

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()

    @staticmethod
    def _matches_preview(
        row: dict[str, Any],
        *,
        actor_session_id: str,
        project_ids: tuple[str, ...],
        base_revision: int,
        file_hash: str,
        file_bytes: int,
        preview_metadata: dict[str, Any],
    ) -> bool:
        if "parsed_fingerprint" not in preview_metadata:
            return (
                str(row.get("actor_session_id") or "") == actor_session_id
                and tuple(str(item) for item in (row.get("project_ids") or []))
                == tuple(project_ids)
                and int(row.get("base_revision") or 0) == base_revision
                and str(row.get("file_hash") or "") == file_hash
                and int(row.get("file_bytes") or 0) == file_bytes
            )
        return (
            str(row.get("actor_session_id") or "") == actor_session_id
            and tuple(str(item) for item in (row.get("project_ids") or [])) == tuple(project_ids)
            and int(row.get("base_revision") or 0) == base_revision
            and json.dumps(
                dict(row.get("preview_metadata") or {}), sort_keys=True, separators=(",", ":")
            )
            == json.dumps(dict(preview_metadata), sort_keys=True, separators=(",", ":"), default=str)
        )

    @staticmethod
    def _matches_reservation(
        row: dict[str, Any],
        *,
        project_ids: tuple[str, ...],
        base_revision: int,
        file_hash: str,
        file_bytes: int,
        request_metadata: dict[str, Any],
    ) -> bool:
        """Match immutable input while allowing recovery from a new session."""

        stored_request = dict(
            dict(row.get("preview_metadata") or {}).get("request") or {}
        )
        protocol_fields = (
            "import_mode",
            "form_key",
            "snapshot_mode",
            "identity_version",
        )
        return (
            tuple(str(item) for item in (row.get("project_ids") or []))
            == tuple(project_ids)
            and int(row.get("base_revision") or 0) == base_revision
            and str(row.get("file_hash") or "") == file_hash
            and int(row.get("file_bytes") or 0) == file_bytes
            and all(
                str(stored_request.get(field) or "")
                == str(request_metadata.get(field) or "")
                for field in protocol_fields
            )
            and stored_request.get("source_binding") == request_metadata.get("source_binding")
            and stored_request.get("scheduled_authorization") == request_metadata.get("scheduled_authorization")
        )

    @staticmethod
    def _run(row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        payload = result.get("upload_payload")
        if isinstance(payload, memoryview):
            result["upload_payload"] = payload.tobytes()
        return result


def _scheduled_preview_identity(request, *, user_id, import_type, org_id="", idempotency_key=""):
    # Structural store guard only. The app-owned authorizer must recheck the
    # current configuration, real configured actor and live claim.
    if not isinstance(request, dict):
        return False
    grant = request.get("scheduled_authorization")
    source_id = "sfh_contracts" if import_type == "contract_ledger" else import_type
    protocol = ("source-config-contract-import-v1" if source_id == "sfh_contracts"
                else "source-config-import-v1")
    if isinstance(grant, dict) and grant.get("protocol") == protocol:
        if (set(grant) != {"protocol", "source_id", "slot_date", "config_revision", "generation",
                          "claim_id", "run_id", "configured_by", "backend_actor"}
                or import_type not in {"project_master", "vendor_master", "contract_ledger"}
                or not isinstance(user_id, str) or not user_id.strip()
                or not isinstance(org_id, str) or not org_id.strip()
                or request.get("org_id") != org_id or request.get("import_type") != import_type
                or request.get("actor_session_id") != ""
                or request.get("project_ids") not in ((), [])
                or request.get("import_mode") != "incremental"
                or grant["source_id"] != source_id or grant["configured_by"] != user_id
                or grant["backend_actor"] != "api-source-nightly:" + source_id.replace("_", "-")
                or type(grant["config_revision"]) is not int or grant["config_revision"] <= 0
                or type(grant["generation"]) is not int or grant["generation"] <= 0
                or not isinstance(grant["claim_id"], str) or not grant["claim_id"]
                or type(grant["run_id"]) is not str or type(grant["slot_date"]) is not str):
            return False
        try:
            if str(uuid.UUID(grant["run_id"])) != grant["run_id"]:
                return False
            if date.fromisoformat(grant["slot_date"]).isoformat() != grant["slot_date"]:
                return False
        except ValueError:
            return False
        # Same original_import_key contract without importing the scheduler
        # back into its import lifecycle dependency.
        expected_key = "source-master-run-" + hashlib.sha256(json.dumps(
            [org_id, user_id, source_id, grant["run_id"]], sort_keys=True,
            ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        return request.get("idempotency_key") == idempotency_key == expected_key
    return False


def inspect_archive(payload: bytes, *, limits: dict[str, int] | None = None) -> dict[str, Any]:
    limits = {
        "expanded_bytes": 50 * 1024 * 1024,
        "ratio": 100,
        "sheets": 50,
        "rows": 100_000,
        "columns": 500,
        "seconds": DEFAULT_ARCHIVE_INSPECTION_SECONDS,
        **(limits or {}),
    }
    start = time.monotonic()
    try:
        archive = zipfile.ZipFile(BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise ImportArchiveRejected("invalid ZIP/XLSX archive") from exc
    with archive:
        infos = archive.infolist()
        member_names = {info.filename for info in infos}
        expanded = sum(info.file_size for info in infos)
        compressed = sum(info.compress_size for info in infos)
        if expanded > limits["expanded_bytes"] or (compressed and expanded / compressed > limits["ratio"]):
            raise ImportArchiveRejected("archive expanded size or compression ratio exceeds limit")
        _validate_external_relationships(archive, infos)
        sheet_count, rows, columns = _worksheet_shape(
            archive,
            infos,
            limits=limits,
            started_at=start,
        )
    if "[Content_Types].xml" not in member_names or "xl/workbook.xml" not in member_names:
        return {
            "sha256": hashlib.sha256(payload).hexdigest(),
            "expanded_bytes": expanded,
            "sheets": 0,
            "rows": 0,
            "columns": 0,
        }
    return {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "expanded_bytes": expanded,
        "sheets": sheet_count,
        "rows": rows,
        "columns": columns,
    }


class ImportLifecycleWorker:
    def __init__(self, store: ImportLifecycleStore, run_id: str) -> None:
        self.store = store
        self.run_id = run_id

    def cancel(self) -> None:
        self.store.cancel(self.run_id)

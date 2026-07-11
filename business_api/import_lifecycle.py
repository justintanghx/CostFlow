"""Preview/confirm lifecycle and archive safety checks for file imports."""

from __future__ import annotations

import hashlib
import secrets
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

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


class ImportLifecycleStore:
    def __init__(self) -> None:
        self.runs: dict[str, ImportLifecycleRun] = {}

    def preview(self, *, payload: bytes, base_revision: int, limits: dict[str, int] | None = None) -> ImportLifecycleRun:
        run = ImportLifecycleRun(run_id=secrets.token_hex(12), base_revision=base_revision, status="validating")
        self.runs[run.run_id] = run
        try:
            run.report = inspect_archive(payload, limits=limits)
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


class PostgresImportLifecycleStore:
    """Durable lifecycle state; production composition must use this store."""

    def __init__(self, dsn: str) -> None:
        if not str(dsn).strip():
            raise RuntimeError("production import lifecycle requires PostgreSQL")
        self.dsn = dsn

    async def claim_confirmation(self, *, run_id: str, token_hash: str, base_revision: int) -> dict[str, Any]:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        async with await AsyncConnection.connect(self.dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    update file_import_runs set status = 'applying', confirmed_at = now(), updated_at = now()
                    where run_id = %s and status = 'awaiting_confirmation'
                      and base_revision = %s and preview_token_hash = %s
                    returning run_id, status, result
                    """,
                    (run_id, base_revision, token_hash),
                )
                row = await cur.fetchone()
        if row is None:
            raise RuntimeError("preview confirmation token is invalid or already claimed")
        return dict(row)


def inspect_archive(payload: bytes, *, limits: dict[str, int] | None = None) -> dict[str, Any]:
    limits = {"expanded_bytes": 50 * 1024 * 1024, "ratio": 100, "sheets": 50, "rows": 100_000, "columns": 500, "seconds": 5, **(limits or {})}
    start = time.monotonic()
    try:
        archive = zipfile.ZipFile(BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise ImportArchiveRejected("invalid ZIP/XLSX archive") from exc
    with archive:
        infos = archive.infolist()
        expanded = sum(info.file_size for info in infos)
        compressed = sum(info.compress_size for info in infos)
        if expanded > limits["expanded_bytes"] or (compressed and expanded / compressed > limits["ratio"]):
            raise ImportArchiveRejected("archive expanded size or compression ratio exceeds limit")
        if any(b"TargetMode=\"External\"" in archive.read(info) for info in infos if info.filename.endswith(".rels")):
            raise ImportArchiveRejected("external links are not allowed")
    from openpyxl import load_workbook

    workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True)
    try:
        if len(workbook.sheetnames) > limits["sheets"]:
            raise ImportArchiveRejected("sheet count exceeds limit")
        rows = columns = 0
        for sheet in workbook.worksheets:
            rows += sheet.max_row or 0
            columns = max(columns, sheet.max_column or 0)
            if rows > limits["rows"] or columns > limits["columns"]:
                raise ImportArchiveRejected("row or column limit exceeds limit")
            if time.monotonic() - start > limits["seconds"]:
                raise ImportArchiveRejected("archive inspection timed out")
    finally:
        workbook.close()
    return {"sha256": hashlib.sha256(payload).hexdigest(), "expanded_bytes": expanded, "sheets": len(workbook.sheetnames), "rows": rows, "columns": columns}


class ImportLifecycleWorker:
    def __init__(self, store: ImportLifecycleStore, run_id: str) -> None:
        self.store = store
        self.run_id = run_id

    def cancel(self) -> None:
        self.store.cancel(self.run_id)

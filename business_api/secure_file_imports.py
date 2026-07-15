"""Authorization-first file import service for the cloud API boundary."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import secrets
import tempfile
import uuid
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, BinaryIO

from .file_imports import (
    BUSINESS_IMPORT_ENTITY_TYPES,
    MAX_IMPORT_FILE_BYTES,
    PARSER_VERSION,
    SOURCE_IMPORT_TYPES,
    ParsedImportFile,
    parse_import_path,
)
from .import_lifecycle import (
    ImportLifecycleStore,
    PostgresImportLifecycleStore,
    inspect_archive,
)
from .models import UserContext
from .permissions import ACTION_IMPORT_SOURCE_DATA, check_business_permission

IMPORT_ACTIONS = {
    "contract_ledger": "import_contract_ledger",
    "cost_code_dict": "import_cost_code_dict",
    "off_process_cost": "import_off_process_cost",
    "project_area": "import_project_area",
    "project_budget": "import_budget",
    "project_master": "import_project_master",
    "vendor_master": "import_vendor_master",
    "worker_roster": "import_worker_roster",
}


@dataclass(frozen=True)
class ImportSpec:
    import_type: str
    entity_type: str
    permission_action: str
    policy_required: bool = False


IMPORT_MANIFEST = {
    **{
        import_type: ImportSpec(import_type, "source_rows", ACTION_IMPORT_SOURCE_DATA)
        for import_type in SOURCE_IMPORT_TYPES
    },
    **{
        import_type: ImportSpec(
            import_type,
            entity_type,
            IMPORT_ACTIONS[import_type],
        )
        for import_type, entity_type in BUSINESS_IMPORT_ENTITY_TYPES.items()
    },
}
POLICY_REQUIRED_IMPORT_TYPES = tuple(
    import_type for import_type, spec in IMPORT_MANIFEST.items() if spec.policy_required
)


class ImportAuthorizationError(PermissionError):
    """Raised before a request is allowed to consume any upload bytes."""


class ImportConflictError(ValueError):
    """Raised for duplicate keys with different content or stale base revisions."""


@dataclass(frozen=True)
class ImportRequest:
    import_type: str
    filename: str
    org_id: str
    project_ids: tuple[str, ...] = ()
    actor_session_id: str = ""
    idempotency_key: str = ""
    base_revision: int = 0
    operation_id: str = ""
    diagnostics_id: str = ""
    import_mode: str = "incremental"


@dataclass
class ImportRun:
    run_id: str
    user_id: str
    request: ImportRequest
    parser_version: str
    status: str = "uploaded"
    file_hash: str = ""
    content_fingerprint: str = ""
    bytes_received: int = 0
    result: dict[str, Any] | None = None
    error: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class InMemoryImportRunStore:
    """Local contract store; migration 020 provides the durable production schema."""

    def __init__(self) -> None:
        self.runs: dict[str, ImportRun] = {}
        self._keys: dict[tuple[str, str, str, str], str] = {}

    def start(
        self,
        *,
        user_id: str,
        request: ImportRequest,
        file_hash: str,
        byte_count: int,
        content_fingerprint: str = "",
    ) -> ImportRun:
        key = (request.org_id, user_id, request.import_type, request.idempotency_key)
        existing_id = self._keys.get(key)
        if existing_id:
            existing = self.runs[existing_id]
            if existing.content_fingerprint != (content_fingerprint or file_hash):
                raise ImportConflictError(
                    "idempotency key was already used for different import content"
                )
            return existing
        run = ImportRun(
            run_id=uuid.uuid4().hex,
            user_id=user_id,
            request=request,
            parser_version=PARSER_VERSION,
            file_hash=file_hash,
            content_fingerprint=content_fingerprint or file_hash,
            bytes_received=byte_count,
            status="validating",
        )
        self.runs[run.run_id] = run
        self._keys[key] = run.run_id
        return run


class SecureImportService:
    def __init__(
        self,
        *,
        repository: Any,
        org_id: str,
        run_store: InMemoryImportRunStore | None = None,
        lifecycle_store: PostgresImportLifecycleStore | None = None,
        current_revision: Callable[[ImportRequest], Awaitable[int]] | None = None,
        max_bytes: int = MAX_IMPORT_FILE_BYTES,
    ) -> None:
        self._repository = repository
        self._org_id = str(org_id).strip()
        self._runs = run_store or InMemoryImportRunStore()
        self._current_revision = current_revision
        self._max_bytes = int(max_bytes)
        self._lifecycle = ImportLifecycleStore()
        self._durable_lifecycle = lifecycle_store
        self._pending: dict[str, tuple[ParsedImportFile, ImportRun, Callable[..., Awaitable[dict[str, Any]]]]] = {}

    async def preview_async_stream(self, *, user: UserContext, request: ImportRequest, stream: AsyncIterable[bytes], apply: Callable[..., Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        await self.authorize(user=user, request=request)
        with tempfile.TemporaryDirectory(prefix="costflow_secure_import_") as tmp_dir:
            staged = os.path.join(tmp_dir, "upload" + os.path.splitext(request.filename)[1])
            file_hash, byte_count = await _stage_async_and_hash(stream, staged, max_bytes=self._max_bytes)
            if self._durable_lifecycle is not None:
                return await self._preview_durable(
                    user=user,
                    request=request,
                    staged=staged,
                    file_hash=file_hash,
                    byte_count=byte_count,
                )
            run = None
            try:
                parsed = parse_import_path(import_type=request.import_type, filename=request.filename, upload_path=staged)
                run = self._runs.start(
                    user_id=user.user_id,
                    request=request,
                    file_hash=file_hash,
                    byte_count=byte_count,
                    content_fingerprint=_parsed_fingerprint(parsed),
                )
                if run.status == "succeeded" and run.result is not None:
                    return dict(run.result)
                existing = self._pending.get(run.run_id)
                if existing is not None:
                    lifecycle = self._lifecycle.runs.get(run.run_id)
                    if lifecycle is not None and lifecycle.status == "awaiting_confirmation":
                        return {
                            "run_id": lifecycle.run_id,
                            "status": lifecycle.status,
                            "preview_token": lifecycle.preview_token,
                            "report": lifecycle.report,
                        }
                with open(staged, "rb") as source:
                    payload = source.read()
                report = await self._preview_report(
                    request=request,
                    parsed=parsed,
                    payload=payload,
                )
                lifecycle = self._lifecycle.preview(
                    payload=payload,
                    base_revision=request.base_revision,
                    report=report,
                )
                run.run_id = lifecycle.run_id
                run.status = "awaiting_confirmation"
                self._pending[lifecycle.run_id] = (parsed, run, apply)
                return {"run_id": lifecycle.run_id, "status": lifecycle.status, "preview_token": lifecycle.preview_token, "report": lifecycle.report}
            except Exception as exc:
                if run is not None:
                    run.status = "failed"
                    run.error = str(exc)
                raise

    async def confirm(
        self,
        *,
        run_id: str,
        token: str,
        base_revision: int,
        user: UserContext | None = None,
        org_id: str = "",
        apply: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        if self._durable_lifecycle is not None:
            if user is None or apply is None or not org_id:
                raise RuntimeError("durable import confirmation requires owner and apply callback")
            claimed = await self._durable_lifecycle.claim_confirmation(
                run_id=run_id,
                org_id=org_id,
                user_id=user.user_id,
                token=token,
                base_revision=base_revision,
            )
            if claimed["status"] == "succeeded" and claimed["result"] is not None:
                return dict(claimed["result"])
            claim_id = str(claimed.get("apply_claim_id") or "")
            if not claim_id:
                raise RuntimeError("durable import claim did not return a claim id")
            try:
                request = _request_from_durable(claimed)
                parsed = ParsedImportFile(**dict(claimed["parsed_state"] or {}))
                run = ImportRun(
                    run_id=str(claimed["run_id"]),
                    user_id=str(claimed["user_id"]),
                    request=request,
                    parser_version=str(claimed["parser_version"]),
                    status="applying",
                    file_hash=str(claimed["file_hash"]),
                    bytes_received=int(claimed["file_bytes"]),
                    created_at=str(claimed.get("created_at") or ""),
                )
                result = await _invoke_apply_with_lease(
                    store=self._durable_lifecycle,
                    run_id=run_id,
                    org_id=org_id,
                    user_id=user.user_id,
                    claim_id=claim_id,
                    apply=apply,
                    parsed=parsed,
                    run=run,
                    idempotency_key=request.idempotency_key,
                )
            except Exception as exc:
                await self._durable_lifecycle.mark_failed(
                    run_id=run_id,
                    org_id=org_id,
                    user_id=user.user_id,
                    claim_id=claim_id,
                    error=str(exc),
                )
                raise
            persisted = await self._durable_lifecycle.mark_succeeded(
                run_id=run_id,
                org_id=org_id,
                user_id=user.user_id,
                claim_id=claim_id,
                result=dict(result),
            )
            return dict(persisted["result"] or {})

        parsed, run, apply = self._pending[run_id]
        lifecycle = self._lifecycle.runs[run_id]
        if lifecycle.status == "succeeded" and lifecycle.result is not None:
            return dict(lifecycle.result)
        if lifecycle.status == "cancelled":
            raise RuntimeError("import was cancelled before apply")
        if lifecycle.preview_token != token or lifecycle.base_revision != base_revision:
            raise RuntimeError("preview confirmation token is invalid")
        lifecycle.status = "applying"
        try:
            result = await _invoke_apply(apply, parsed, run, run.request.idempotency_key)
            lifecycle.result = dict(result)
            lifecycle.status = "succeeded"
            run.status = "succeeded"
            run.result = dict(result)
            return dict(result)
        except Exception as exc:
            lifecycle.status = "failed"
            lifecycle.error = str(exc)
            run.status = "failed"
            run.error = str(exc)
            raise

    async def cancel(
        self,
        run_id: str,
        *,
        user: UserContext | None = None,
        org_id: str = "",
    ) -> dict[str, Any]:
        if self._durable_lifecycle is not None:
            if user is None or not org_id:
                raise RuntimeError("durable import cancellation requires owner")
            return await self._durable_lifecycle.cancel(
                run_id,
                org_id=org_id,
                user_id=user.user_id,
            )
        self._lifecycle.cancel(run_id)
        run = self._lifecycle.runs[run_id]
        return {"run_id": run_id, "status": run.status}

    async def authorize(self, *, user: UserContext, request: ImportRequest) -> None:
        if not str(user.user_id or "").strip() or not str(request.actor_session_id or "").strip():
            raise ImportAuthorizationError("actor and actor_session_id are required before upload")
        if not self._org_id or request.org_id != self._org_id:
            raise ImportAuthorizationError("import org is not authorized")
        spec = IMPORT_MANIFEST.get(request.import_type)
        if spec is None or not request.idempotency_key:
            raise ImportAuthorizationError(
                "import_type and idempotency_key are required before upload"
            )
        if request.project_ids and user.role not in {"admin", "super_admin"}:
            if not set(request.project_ids).issubset(set(user.project_ids)):
                raise ImportAuthorizationError("import project scope is not authorized")
        decision = await check_business_permission(
            self._repository,
            user,
            action=spec.permission_action,
            project_ids=list(request.project_ids),
        )
        if not decision.allowed:
            raise ImportAuthorizationError(decision.reason)
        has_existing_run = await self._has_existing_run(
            user_id=user.user_id, request=request
        )
        if self._current_revision is not None and not has_existing_run:
            revision = await self._current_revision(request)
            if request.base_revision != revision:
                raise ImportConflictError(
                    f"base_revision {request.base_revision} is stale; current revision is {revision}"
                )

    async def _has_existing_run(self, *, user_id: str, request: ImportRequest) -> bool:
        if self._durable_lifecycle is not None:
            existing = await self._durable_lifecycle.find_idempotent_preview(
                org_id=request.org_id,
                user_id=user_id,
                import_type=request.import_type,
                idempotency_key=request.idempotency_key,
            )
            return existing is not None
        key = (request.org_id, user_id, request.import_type, request.idempotency_key)
        return key in self._runs._keys

    async def _preview_durable(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        staged: str,
        file_hash: str,
        byte_count: int,
    ) -> dict[str, Any]:
        parsed = parse_import_path(
            import_type=request.import_type,
            filename=request.filename,
            upload_path=staged,
        )
        with open(staged, "rb") as source:
            payload = source.read()
        report = await self._preview_report(
            request=request,
            parsed=parsed,
            payload=payload,
        )
        preview_token = secrets.token_urlsafe(24)
        request_metadata = asdict(request)
        parsed_fingerprint = _parsed_fingerprint(parsed)
        persisted = await self._durable_lifecycle.persist_preview(
            org_id=request.org_id,
            user_id=user.user_id,
            actor_session_id=request.actor_session_id,
            import_type=request.import_type,
            project_ids=request.project_ids,
            idempotency_key=request.idempotency_key,
            base_revision=request.base_revision,
            file_hash=file_hash,
            file_bytes=byte_count,
            parser_version=PARSER_VERSION,
            preview_token=preview_token,
            preview_report=report,
            preview_metadata={
                "request": request_metadata,
                "parsed_fingerprint": parsed_fingerprint,
            },
            upload_payload=payload,
            parsed_state=asdict(parsed),
        )
        if not persisted.pop("_created", False):
            if persisted["status"] == "succeeded" and persisted["result"] is not None:
                return dict(persisted["result"])
            raise ImportConflictError(
                "idempotent import preview already exists; use its original confirmation token"
            )
        return {
            "run_id": persisted["run_id"],
            "status": persisted["status"],
            "preview_token": preview_token,
            "report": dict(persisted["preview_report"] or {}),
        }

    async def _preview_report(
        self,
        *,
        request: ImportRequest,
        parsed: ParsedImportFile,
        payload: bytes,
    ) -> dict[str, Any]:
        suffix = os.path.splitext(request.filename)[1].casefold()
        if suffix in {".xlsx", ".xlsm", ".zip"}:
            report = inspect_archive(payload)
        else:
            report = {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "expanded_bytes": len(payload),
                "sheets": 0,
                "columns": len(parsed.source_columns),
            }
        report.update(
            {
                "rows": len(parsed.rows),
                "rows_skipped": int(parsed.rows_skipped),
                "source_columns": list(parsed.source_columns),
                "matched_columns": dict(parsed.matched_columns),
                "warnings": list(parsed.warnings),
                "import_mode": request.import_mode,
            }
        )
        if parsed.source_kind == "source_rows" and parsed.source_key:
            reconciliation = await self._repository.preview_source_import(
                source_key=parsed.source_key,
                incoming_record_keys=tuple(
                    str(row.get("record_key") or "") for row in parsed.rows
                ),
                import_mode=request.import_mode,
            )
            report["identity_reconciliation"] = reconciliation
        return report

    async def process(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        stream: BinaryIO,
        apply: Callable[[ParsedImportFile, ImportRun, str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        await self.authorize(user=user, request=request)
        with tempfile.TemporaryDirectory(prefix="costflow_secure_import_") as tmp_dir:
            staged = os.path.join(tmp_dir, "upload" + os.path.splitext(request.filename)[1])
            file_hash, byte_count = _stage_and_hash(stream, staged, max_bytes=self._max_bytes)
            run = self._runs.start(
                user_id=user.user_id, request=request, file_hash=file_hash, byte_count=byte_count
            )
            if run.status == "succeeded" and run.result is not None:
                return dict(run.result)
            try:
                parsed = parse_import_path(
                    import_type=request.import_type, filename=request.filename, upload_path=staged
                )
                run.status = "awaiting_confirmation"
                result = await _invoke_apply(apply, parsed, run, request.idempotency_key)
                run.status = "succeeded"
                run.result = dict(result)
                return dict(result)
            except Exception as exc:
                run.status = "failed"
                run.error = str(exc)
                raise

    async def process_bytes(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        data: bytes,
        apply: Callable[[ParsedImportFile, ImportRun, str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        return await self.process(user=user, request=request, stream=BytesIO(data), apply=apply)

    async def process_async_stream(
        self,
        *,
        user: UserContext,
        request: ImportRequest,
        stream: AsyncIterable[bytes],
        apply: Callable[[ParsedImportFile, ImportRun, str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        await self.authorize(user=user, request=request)
        with tempfile.TemporaryDirectory(prefix="costflow_secure_import_") as tmp_dir:
            staged = os.path.join(tmp_dir, "upload" + os.path.splitext(request.filename)[1])
            file_hash, byte_count = await _stage_async_and_hash(
                stream, staged, max_bytes=self._max_bytes
            )
            run = self._runs.start(
                user_id=user.user_id, request=request, file_hash=file_hash, byte_count=byte_count
            )
            if run.status == "succeeded" and run.result is not None:
                return dict(run.result)
            try:
                parsed = parse_import_path(
                    import_type=request.import_type, filename=request.filename, upload_path=staged
                )
                run.status = "awaiting_confirmation"
                result = await _invoke_apply(apply, parsed, run, request.idempotency_key)
                run.status = "succeeded"
                run.result = dict(result)
                return dict(result)
            except Exception as exc:
                run.status = "failed"
                run.error = str(exc)
                raise


def _request_from_durable(row: dict[str, Any]) -> ImportRequest:
    metadata = dict(row.get("preview_metadata") or {})
    request_state = dict(metadata.get("request") or {})
    request_state["project_ids"] = tuple(request_state.get("project_ids") or ())
    return ImportRequest(**request_state)


def _parsed_fingerprint(parsed: ParsedImportFile) -> str:
    state = asdict(parsed)
    for row in state.get("rows", []):
        if isinstance(row, dict):
            for key in ("source_artifact_path", "imported_at", "updated_at"):
                row.pop(key, None)
    canonical = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _stage_and_hash(
    stream: BinaryIO, path: str, *, max_bytes: int = MAX_IMPORT_FILE_BYTES
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(path, "wb") as target:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("uploaded import file exceeds 50 MB")
            digest.update(chunk)
            target.write(chunk)
    return digest.hexdigest(), total


async def _stage_async_and_hash(
    stream: AsyncIterable[bytes], path: str, *, max_bytes: int = MAX_IMPORT_FILE_BYTES
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with open(path, "wb") as target:
        async for chunk in stream:
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("uploaded import file exceeds 50 MB")
            digest.update(chunk)
            target.write(chunk)
    return digest.hexdigest(), total


async def _invoke_apply(
    apply: Callable[..., Awaitable[dict[str, Any]]],
    parsed: ParsedImportFile,
    run: ImportRun,
    idempotency_key: str,
) -> dict[str, Any]:
    parameters = tuple(inspect.signature(apply).parameters.values())
    accepts_key = len(parameters) >= 3 or any(
        parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters
    )
    if accepts_key:
        return await apply(parsed, run, idempotency_key)
    return await apply(parsed, run)


async def _invoke_apply_with_lease(
    *,
    store: PostgresImportLifecycleStore,
    run_id: str,
    org_id: str,
    user_id: str,
    claim_id: str,
    apply: Callable[..., Awaitable[dict[str, Any]]],
    parsed: ParsedImportFile,
    run: ImportRun,
    idempotency_key: str,
) -> dict[str, Any]:
    apply_task = asyncio.create_task(_invoke_apply(apply, parsed, run, idempotency_key))
    heartbeat_task = asyncio.create_task(
        _renew_apply_lease(
            store=store,
            run_id=run_id,
            org_id=org_id,
            user_id=user_id,
            claim_id=claim_id,
        )
    )
    try:
        done, _pending = await asyncio.wait(
            {apply_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED
        )
    except BaseException:
        apply_task.cancel()
        heartbeat_task.cancel()
        await asyncio.gather(apply_task, heartbeat_task, return_exceptions=True)
        raise
    if apply_task in done:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        return await apply_task

    apply_task.cancel()
    try:
        await apply_task
    except asyncio.CancelledError:
        pass
    heartbeat_error = heartbeat_task.exception()
    raise RuntimeError("import apply lease heartbeat failed") from heartbeat_error


async def _renew_apply_lease(
    *,
    store: PostgresImportLifecycleStore,
    run_id: str,
    org_id: str,
    user_id: str,
    claim_id: str,
) -> None:
    interval = max(0.25, store.lease_seconds / 3)
    while True:
        await asyncio.sleep(interval)
        await store.renew_claim(
            run_id=run_id,
            org_id=org_id,
            user_id=user_id,
            claim_id=claim_id,
        )

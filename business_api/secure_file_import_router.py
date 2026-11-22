"""Opt-in raw-body import router; W00-2 mounts it instead of the legacy route."""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .models import UserContext
from .secure_file_imports import (
    ImportAuthorizationError,
    ImportConflictError,
    ImportRequest,
    SecureImportService,
)
from .source_identity import validate_source_import_contract


def create_secure_file_import_router(
    service: SecureImportService,
    *,
    resolve_user: Callable[[Request], Awaitable[UserContext]],
    require_session: Callable[[UserContext, str], Awaitable[None]],
    apply: Callable[[Any, Any, str], Awaitable[dict[str, Any]]],
) -> APIRouter:
    """Build a raw-body endpoint so authorization happens before request.stream()."""
    router = APIRouter()

    @router.post("/imports/files")
    async def secure_import(request: Request) -> dict[str, Any]:
        try:
            metadata = _import_request_from_headers(request)
            user = await resolve_user(request)
            await require_session(user, metadata.actor_session_id)
            return await service.preview_async_stream(
                user=user, request=metadata, stream=request.stream(), apply=apply
            )
        except ImportAuthorizationError as exc:
            raise HTTPException(
                status_code=403, detail={"code": "business_permission_denied", "message": str(exc)}
            ) from exc
        except ImportConflictError as exc:
            raise HTTPException(
                status_code=409, detail={"code": "revision_conflict", "message": str(exc)}
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail={"code": "invalid_import_file", "message": str(exc)}
            ) from exc

    @router.post("/imports/files/resume")
    async def resume_secure_import(request: Request) -> dict[str, Any]:
        try:
            metadata = _import_request_from_headers(request)
            user = await resolve_user(request)
            await require_session(user, metadata.actor_session_id)

            async def reauthorize():
                current = await resolve_user(request)
                await require_session(current, metadata.actor_session_id)
                if current != user:
                    raise ImportAuthorizationError("import recovery identity changed")
                return current

            return await service.resume_preview(
                user=user, request=metadata, reauthorize=reauthorize)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "import_not_found", "message": str(exc)},
            ) from exc
        except ImportAuthorizationError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "business_permission_denied", "message": str(exc)},
            ) from exc
        except ImportConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "revision_conflict", "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_import_file", "message": str(exc)},
            ) from exc

    @router.post("/imports/files/cancel-by-idempotency")
    async def cancel_secure_import_identity(request: Request) -> dict[str, Any]:
        try:
            metadata = _import_request_from_headers(request)
            user = await resolve_user(request)
            await require_session(user, metadata.actor_session_id)
            return await service.cancel_preview_identity(user=user, request=metadata)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail={"code": "import_not_found", "message": str(exc)},
            ) from exc
        except ImportAuthorizationError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "business_permission_denied", "message": str(exc)},
            ) from exc
        except (ImportConflictError, RuntimeError) as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "import_conflict", "message": str(exc)},
            ) from exc

    return router


def _import_request_from_headers(request: Request) -> ImportRequest:
    raw_revision = request.headers.get("X-CostFlow-Base-Revision", "").strip()
    if not raw_revision:
        raise ValueError("X-CostFlow-Base-Revision is required")
    try:
        base_revision = int(raw_revision)
    except ValueError as exc:
        raise ValueError("X-CostFlow-Base-Revision must be an integer") from exc
    import_mode = request.headers.get("X-CostFlow-Import-Mode", "incremental").strip().casefold()
    import_type = request.headers.get("X-CostFlow-Import-Type", "").strip()
    (
        import_mode,
        form_key,
        snapshot_mode,
        identity_version,
    ) = validate_source_import_contract(
        import_type=import_type,
        import_mode=import_mode,
        form_key=request.headers.get("X-CostFlow-Form-Key", ""),
        snapshot_mode=request.headers.get("X-CostFlow-Snapshot-Mode", ""),
        identity_version=request.headers.get("X-CostFlow-Identity-Version", ""),
    )
    raw_mapping = request.headers.get("X-CostFlow-Column-Mapping", "")
    if len(raw_mapping) > 8192:
        raise ValueError("supplier_column_mapping_too_large")
    column_mapping = json.loads(raw_mapping) if raw_mapping else None
    filename = request.headers.get("X-CostFlow-Filename", "upload.bin").strip()
    filename_encoding = request.headers.get("X-CostFlow-Filename-Encoding", "").strip()
    if filename_encoding:
        if filename_encoding != "percent-utf-8":
            raise ValueError("unsupported filename encoding")
        if re.search(r"%(?![0-9A-Fa-f]{2})", filename):
            raise ValueError("invalid percent-encoded filename")
        filename = urllib.parse.unquote(filename, encoding="utf-8", errors="strict")
    return ImportRequest(
        import_type=import_type,
        filename=filename,
        org_id=request.headers.get("X-CostFlow-Org-Id", "").strip(),
        project_ids=tuple(
            project_id.strip()
            for project_id in request.headers.get("X-CostFlow-Project-Ids", "").split(",")
            if project_id.strip()
        ),
        actor_session_id=request.headers.get("X-CostFlow-Actor-Session-Id", "").strip(),
        idempotency_key=request.headers.get("Idempotency-Key", "").strip(),
        base_revision=base_revision,
        operation_id=str(getattr(request.state, "operation_id", "")).strip(),
        diagnostics_id=str(getattr(request.state, "diagnostics_id", "")).strip(),
        import_mode=import_mode,
        form_key=form_key,
        snapshot_mode=snapshot_mode,
        identity_version=identity_version,
        column_mapping=column_mapping,
    )

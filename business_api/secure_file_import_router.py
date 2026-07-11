"""Opt-in raw-body import router; W00-2 mounts it instead of the legacy route."""

from __future__ import annotations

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


def create_secure_file_import_router(
    service: SecureImportService,
    *,
    resolve_user: Callable[[Request], Awaitable[UserContext]],
    apply: Callable[[Any, Any], Awaitable[dict[str, Any]]],
) -> APIRouter:
    """Build a raw-body endpoint so authorization happens before request.stream()."""
    router = APIRouter()

    @router.post("/imports/secure-file")
    async def secure_import(request: Request) -> dict[str, Any]:
        metadata = ImportRequest(
            import_type=request.headers.get("X-CostFlow-Import-Type", "").strip(),
            filename=request.headers.get("X-CostFlow-Filename", "upload.bin").strip(),
            org_id=request.headers.get("X-CostFlow-Org-Id", "").strip(),
            project_ids=tuple(filter(None, request.headers.get("X-CostFlow-Project-Ids", "").split(","))),
            actor_session_id=request.headers.get("X-CostFlow-Actor-Session-Id", "").strip(),
            idempotency_key=request.headers.get("Idempotency-Key", "").strip(),
            base_revision=int(request.headers.get("X-CostFlow-Base-Revision", "0")),
        )
        user = await resolve_user(request)
        try:
            return await service.process_async_stream(
                user=user, request=metadata, stream=request.stream(), apply=apply
            )
        except ImportAuthorizationError as exc:
            raise HTTPException(status_code=403, detail={"code": "business_permission_denied", "message": str(exc)}) from exc
        except ImportConflictError as exc:
            raise HTTPException(status_code=409, detail={"code": "import_conflict", "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "invalid_import_file", "message": str(exc)}) from exc

    return router

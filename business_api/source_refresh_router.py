"""Authenticated collection leases; no browser credentials cross this boundary."""
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .source_refresh import RefreshRejected


class BeginRefresh(BaseModel):
    model_config = {"extra": "forbid"}
    source_key: Literal["speed_lark", "payment_lark"]
    begin_key: str = Field(min_length=1, max_length=256)


class RefreshAction(BaseModel):
    model_config = {"extra": "forbid"}
    source_key: Literal["speed_lark", "payment_lark"]
    action: Literal["renew", "read", "failed", "cancelled"]


class OriginalFormRefresh(BaseModel):
    model_config = {"extra": "forbid"}
    source_key: Literal["speed_lark", "payment_lark"]
    begin_key: str = Field(min_length=1, max_length=256)
    record_keys: list[str] = Field(min_length=1, max_length=500)
    capture_id: str = Field(default="", max_length=64)


def create_source_refresh_router(authority, original_form_handler=None):
    router = APIRouter()

    @router.post("/source/refresh/begin")
    async def begin(body: BeginRefresh, request: Request):
        store, user, session = await authority(request)
        try:
            return await store.begin(user=user, session_id=session,
                                     source_key=body.source_key, begin_key=body.begin_key)
        except RefreshRejected as exc:
            raise HTTPException(409, detail={"code": exc.code}) from exc

    @router.post("/source/refresh/original-forms")
    async def original_forms(body: OriginalFormRefresh, request: Request):
        _store, user, session = await authority(request)
        if original_form_handler is None:
            raise HTTPException(503, detail={"code": "original_form_refresh_unavailable"})
        from .repository import MutationRejected, RevisionConflict
        try:
            return await original_form_handler(body, request, user, session)
        except MutationRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code}) from exc
        except RevisionConflict as exc:
            raise HTTPException(409, detail={"code": "revision_conflict",
                "current_revision": exc.current_revision}) from exc
        except ValueError as exc:
            # Only bounded internal codes, never provider forms or data.
            code = str(exc)
            if not code.replace("_", "").isalnum():
                code = "original_form_refresh_failed"
            raise HTTPException(409, detail={"code": code[:100]}) from exc

    @router.post("/source/refresh/{run_id}")
    async def operate(run_id: str, body: RefreshAction, request: Request):
        import uuid

        store, user, session = await authority(request)
        try:
            uuid.UUID(run_id)
        except ValueError as exc:
            raise HTTPException(400, detail={"code": "source_refresh_invalid_run"}) from exc
        try:
            return await store.operate(user=user, session_id=session,
                source_key=body.source_key, run_id=run_id, action=body.action)
        except RefreshRejected as exc:
            raise HTTPException(409, detail={"code": exc.code}) from exc

    return router

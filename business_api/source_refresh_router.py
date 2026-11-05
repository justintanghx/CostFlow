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


def create_source_refresh_router(authority):
    router = APIRouter()

    @router.post("/source/refresh/begin")
    async def begin(body: BeginRefresh, request: Request):
        store, user, session = await authority(request)
        try:
            return await store.begin(user=user, session_id=session,
                                     source_key=body.source_key, begin_key=body.begin_key)
        except RefreshRejected as exc:
            raise HTTPException(409, detail={"code": exc.code}) from exc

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

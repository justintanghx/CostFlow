"""Authenticated organization-specific desktop edition delivery."""
from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from costflow.services.business_edition_crypto import key_id, org_key

from .models import UserContext


def release_key(user):
    filename = os.environ.get("COSTFLOW_BUSINESS_EDITION_MASTER_FILE")
    try:
        if filename:
            return org_key(Path(filename).read_bytes(), user.org_id)
    except (OSError, ValueError):
        pass
    raise HTTPException(status_code=503, detail={"code": "business_edition_key_unavailable"})

def login_edition_key(user, expected):
    if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
        return None
    key = release_key(user)
    if key_id(key) != expected:
        return None
    return {"org_id": user.org_id, "user_id": user.user_id, "key": base64.b64encode(key).decode("ascii")}


def create_business_edition_router(require_user):
    router = APIRouter(prefix="/runtime/business-edition")

    def response(data):
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    @router.get("/key")
    def unlock(key_id: str, user: UserContext = Depends(require_user)):
        receipt = login_edition_key(user, key_id)
        if receipt is None:
            raise HTTPException(status_code=404, detail={"code": "business_edition_key_unknown"})
        return response(receipt)

    return router

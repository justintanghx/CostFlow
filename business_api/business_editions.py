"""Authenticated organization-specific desktop edition delivery."""
from __future__ import annotations

import base64
import json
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

    @router.get("/patch")
    def patch(base: str, offset: int = 0, since: int = 0, user: UserContext = Depends(require_user)):
        if not re.fullmatch("[0-9a-f]{64}", base) or offset < 0 or since < 0:
            raise HTTPException(status_code=400, detail={"code": "business_edition_invalid_base"})
        root = os.environ.get("COSTFLOW_BUSINESS_EDITION_PUBLICATION")
        if not root:
            raise HTTPException(status_code=503, detail={"code": "business_edition_publication_unavailable"})
        directory = Path(root) / key_id(release_key(user))
        receipt = directory / (base + ".json")
        if not receipt.is_file():
            return response({"patch": None})
        meta = json.loads(receipt.read_bytes())
        if meta["sequence"] <= since:
            meta = next((entry for path in sorted((directory / base).glob("*.json"), key=lambda p: int(p.stem))
                         if (entry := json.loads(path.read_bytes()))["sequence"] > since), None)
            if meta is None:
                return response({"patch": None})
        if meta.get("base") != base or not re.fullmatch("[0-9a-f]{64}", meta["sha256"]):
            raise HTTPException(status_code=503, detail={"code": "business_edition_invalid_publication"})
        if offset >= meta["size"]:
            raise HTTPException(status_code=400, detail={"code": "business_edition_invalid_range"})
        with (directory / (meta["sha256"] + ".patch")).open("rb") as source:
            if os.fstat(source.fileno()).st_size != meta["size"]:
                raise HTTPException(status_code=503, detail={"code": "business_edition_invalid_publication"})
            source.seek(offset)
            chunk = source.read(256 * 1024)
        return response({"patch": meta, "offset": offset, "bytes": base64.b64encode(chunk).decode("ascii")})

    return router

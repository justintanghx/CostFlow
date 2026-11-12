"""Supported admin/import boundary for a journaled contract recovery."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .source_contract_recovery import (
    RecoveryRejected,
    read_recovery_status,
    recover_contract_replacement,
    require_recovery_actor,
)


class RestoreContractRebuild(BaseModel):
    model_config = {"extra": "forbid"}
    base_revision: int = Field(ge=0, strict=True)


_RESTORE_ERRORS = frozenset({
    "source_contract_global_recovery_actor_required", "source_contract_recovery_not_applied",
    "source_contract_recovery_snapshot_invalid", "source_contract_recovery_inputs_changed_no_overwrite",
    "source_contract_recovery_schema_changed", "source_contract_recovery_original_rows_missing",
    "source_contract_recovery_readback_failed",
})


def create_source_contract_recovery_router(*, resolve_user):
    router = APIRouter()

    async def authority(request):
        user = await resolve_user(request)
        session = request.headers.get("X-CostFlow-Actor-Session-Id", "").strip()
        await require_recovery_actor(request.app.state.repository, user, session)
        return user, session

    async def execute(request, rebuild_id, body=None):
        try:
            user, session = await authority(request)
            if not re.fullmatch(r"[0-9a-f]{64}", rebuild_id):
                raise RecoveryRejected(400, "source_contract_recovery_id_invalid")
            repository = request.app.state.repository
            if body is None:
                result = await read_recovery_status(repository, rebuild_id, user=user)
            else:
                key = request.headers.get("Idempotency-Key", "").strip()
                if not key or len(key) > 256:
                    raise RecoveryRejected(400, "source_contract_recovery_idempotency_required")

                async def reauthorize():
                    current, current_session = await authority(request)
                    if (current.org_id, current.user_id, current_session) != (user.org_id, user.user_id, session):
                        raise RecoveryRejected(401, "account_changed")

                result = await recover_contract_replacement(repository, rebuild_id,
                    user=user, session_id=session, idempotency_key=key, base_revision=body.base_revision,
                    impact=request.app.state.impact_graph.resolve("restore", "contract_ledger"),
                    operation_id=request.state.operation_id, diagnostics_id=request.state.diagnostics_id,
                    reauthorize=reauthorize)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except RecoveryRejected as exc:
            raise HTTPException(exc.status_code, detail={"code": exc.code}) from None
        except HTTPException:
            raise
        except ValueError as exc:
            code = str(exc)
            if code in _RESTORE_ERRORS:
                raise HTTPException(409, detail={"code": code}) from None
            raise HTTPException(503, detail={"code": "source_contract_recovery_outcome_unconfirmed"}) from None
        except Exception:
            # A failed/lost commit acknowledgement is not evidence of rollback.
            # Read this rebuild's durable status before any retry or new key.
            raise HTTPException(503, detail={"code": "source_contract_recovery_outcome_unconfirmed"}) from None

    @router.get("/imports/contracts/rebuilds/{rebuild_id}")
    async def status(rebuild_id: str, request: Request):
        return await execute(request, rebuild_id)

    @router.post("/imports/contracts/rebuilds/{rebuild_id}/restore")
    async def restore(rebuild_id: str, body: RestoreContractRebuild, request: Request):
        return await execute(request, rebuild_id, body)

    return router

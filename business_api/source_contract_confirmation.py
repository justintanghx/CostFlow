"""Owned interrupted-confirm recovery through the ordinary import boundary.

This rotates a preview secret only. It neither changes a run's owner/status nor
executes an import. Deployments must drain pre-fencing workers before enabling
the candidate, including when recovering a run created by an older version.
"""

from __future__ import annotations

import secrets
from dataclasses import asdict

from .dependency_scopes import lock_source_import_inputs
from .file_imports import ParsedImportFile
from .import_lifecycle import PostgresImportLifecycleStore
from .models import UserContext
from .permissions import check_business_permission
from .postgres_repository import PostgresBusinessRepository


def _input_identity(request):
    # A new HTTP request/login has new diagnostics/session identifiers. They do
    # not authorize changing any of the original preview's business inputs.
    return {key: value for key, value in asdict(request).items()
            if key not in {"actor_session_id", "operation_id", "diagnostics_id"}}


async def recover_expired_contract_preview(service, *, user, request, existing, reauthorize):
    from .secure_file_imports import (
        ImportAuthorizationError,
        ImportConflictError,
        _request_from_durable,
        _verify_durable_preview_binding,
    )
    from .source_contract_import import SOURCE_KIND
    from .source_contract_rebuild import REPLACE_MODE, replacement_id

    repository, store = service._repository, service._durable_lifecycle
    if (type(user) is not UserContext or user.org_id != "local"
            or user.role not in {"admin", "super_admin"} or user.force_password_change
            or not user.user_id or user.user_id == "local" or not request.actor_session_id
            or not callable(reauthorize)):
        raise ImportAuthorizationError("contract recovery requires the current authorized owner")
    if (not isinstance(repository, PostgresBusinessRepository)
            or not isinstance(store, PostgresImportLifecycleStore)
            or repository._pool is not store._pool):
        raise ImportConflictError("contract recovery requires the bound PostgreSQL lifecycle")
    original = _request_from_durable(existing)
    if (existing["user_id"] != user.user_id or existing["org_id"] != user.org_id
            or original.import_type != "contract_ledger"
            or original.scheduled_authorization is not None
            or _input_identity(original) != _input_identity(request)):
        raise ImportConflictError("contract recovery preview input changed")
    parsed = ParsedImportFile(**existing["parsed_state"])
    if parsed.source_kind != SOURCE_KIND or parsed.source_key != "sfh_contracts":
        raise ImportConflictError("contract recovery requires a verified source capture")
    _verify_durable_preview_binding(existing, parsed=parsed)
    rebuild_id = (replacement_id(parsed.source_metadata)
                  if parsed.source_metadata.get("mode") == REPLACE_MODE else None)
    binding = {key: existing[key] for key in (
        "run_id", "file_hash", "file_bytes", "parser_version", "base_revision", "apply_claim_id",
    )}
    fingerprint = existing["preview_metadata"]["parsed_fingerprint"]
    report = dict(existing.get("preview_report") or {})
    # No second full parsed graph or upload is retained during row-lock SQL.
    del parsed
    token = secrets.token_urlsafe(24)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            # Same ordering as native publication: business fence, then lifecycle.
            # This fence does not advance a business/dependency revision.
            await lock_source_import_inputs(cur, org_id=user.org_id)
            current = await reauthorize()
            if current != user:
                raise ImportAuthorizationError("contract recovery identity changed")
            decision = await check_business_permission(repository, current, action="import_contract_ledger")
            if not decision.allowed:
                raise ImportAuthorizationError("contract recovery permission was revoked")
            await cur.execute(
                "select run_id::text as run_id,file_hash,file_bytes,parser_version,base_revision,"
                "apply_claim_id::text as apply_claim_id,status,result,error,confirmed_at,"
                "apply_lease_until <= clock_timestamp() as lease_expired,"
                "preview_metadata->>'parsed_fingerprint' as parsed_fingerprint "
                "from file_import_runs where run_id=%s and org_id=%s and user_id=%s for update",
                (binding["run_id"], user.org_id, user.user_id),
            )
            locked = await cur.fetchone()
            if not locked:
                raise ImportConflictError("contract recovery owner changed")
            if locked["status"] == "succeeded" and locked["result"] is not None:
                return {"run_id": binding["run_id"], "status": "succeeded", "result": locked["result"]}
            if (any(locked[key] != value for key, value in binding.items())
                    or locked["parsed_fingerprint"] != fingerprint
                    or locked["status"] != "applying" or locked["lease_expired"] is not True
                    or not locked["apply_claim_id"] or locked["confirmed_at"] is None
                    or locked["result"] is not None or locked["error"] is not None):
                raise ImportConflictError("contract recovery has a live claim or changed state")
            # Old candidates committed domain data separately from lifecycle.
            # Never interpret a missing lifecycle result as proof of no commit.
            await cur.execute("select 1 from business_mutations where idempotency_key=%s limit 1",
                              (original.idempotency_key,))
            if await cur.fetchone():
                raise ImportConflictError("contract recovery outcome is unconfirmed")
            if rebuild_id:
                await cur.execute("select 1 from business_source_contract_rebuilds "
                                  "where org_id=%s and rebuild_id=%s", (user.org_id, rebuild_id))
                if await cur.fetchone():
                    raise ImportConflictError("contract recovery outcome is unconfirmed")
            await cur.execute("select revision from business_revisions where entity_key=%s",
                              ("file_import:contract_ledger",))
            revision = await cur.fetchone()
            if (int(revision["revision"]) if revision else 0) != original.base_revision:
                raise ImportConflictError("contract recovery base revision is stale")
            # The original capture, master preparation and complete ledger OCC
            # are rechecked by normal confirm; recovery never skips those checks.
            await cur.execute(
                "update file_import_runs set preview_token_hash=%s,updated_at=now() "
                "where run_id=%s and org_id=%s and user_id=%s and status='applying' "
                "and apply_claim_id=%s and apply_lease_until <= clock_timestamp() "
                "and result is null and error is null returning run_id::text as run_id",
                (store._token_hash(token), binding["run_id"], user.org_id, user.user_id,
                 binding["apply_claim_id"]),
            )
            if not await cur.fetchone():
                raise ImportConflictError("contract recovery claim changed")
    return {"run_id": binding["run_id"], "status": "recovery_confirmation_required",
            "preview_token": token, "report": report,
            "recovery": {"kind": "expired_contract_apply", "persisted_status": "applying",
                         "requires_confirmation": True}}

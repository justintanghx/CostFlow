"""Authenticated recovery of one journaled contract import, not a rollback runner.

The original input journal remains private. Existing mutation receipts, import
revision, dependency fence, change events and leased projection jobs own the
business terminal. A lost response is resolved by the same receipt, never by
constructing a new actor, importing a snapshot or bypassing newer manual inputs.
"""

from __future__ import annotations

import uuid

from .dependency_scopes import DependencyScope, lock_source_import_inputs
from .models import MutationDryRunRequest, UserContext
from .permissions import check_business_permission
from .postgres_repository import PostgresBusinessRepository, _append_change_event
from .recovery_inputs import advance_input_revision
from .source_contract_rebuild import queue_source_contract_projection_jobs, restore_replacement

ENTITY_KEY = "file_import:contract_ledger"
PROTOCOL = "source-contract-recovery.v1"


class RecoveryRejected(Exception):
    def __init__(self, status_code, code):
        self.status_code = status_code
        self.code = code
        super().__init__(code)


async def require_recovery_actor(repository, user, session_id):
    if (type(user) is not UserContext or user.org_id != "local"
            or user.role not in {"admin", "super_admin"} or user.force_password_change
            or not user.user_id or user.user_id == "local" or not session_id):
        raise RecoveryRejected(403, "source_contract_recovery_forbidden")
    decision = await check_business_permission(repository, user, action="import_contract_ledger")
    if not decision.allowed:
        raise RecoveryRejected(403, "source_contract_recovery_forbidden")
    if not isinstance(repository, PostgresBusinessRepository) or repository._pool is None:
        raise RecoveryRejected(503, "source_contract_recovery_transaction_required")


async def _require_schema(cur):
    await cur.execute("select to_regclass('business_source_contract_rebuilds') is not null as ready")
    if (await cur.fetchone())["ready"] is not True:
        raise RecoveryRejected(503, "source_contract_recovery_migration_required")


def receipt(saved):
    """Explicit allowlist: neither audit payloads nor journal snapshots are public."""
    value = saved["authoritative_result"] or {}
    if value.get("protocol") != PROTOCOL:
        raise RecoveryRejected(409, "source_contract_recovery_receipt_unavailable")
    return {key: value[key] for key in (
        "protocol", "rebuild_id", "status", "audit_id", "operation_id", "diagnostics_id",
        "revision", "event_sequence", "requires_reprojection", "queued_job_count",
    )}


async def read_recovery_status(repository, rebuild_id, *, user):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("set transaction isolation level repeatable read read only")
            await _require_schema(cur)
            await cur.execute("select status from business_source_contract_rebuilds "
                              "where org_id=%s and rebuild_id=%s", (user.org_id, rebuild_id))
            saved = await cur.fetchone()
            if not saved:
                raise RecoveryRejected(404, "source_contract_recovery_not_found")
            await cur.execute("select revision from business_revisions where entity_key=%s", (ENTITY_KEY,))
            revision = await cur.fetchone()
            result = {"rebuild_id": rebuild_id, "status": saved["status"],
                      "revision": int(revision["revision"]) if revision else 0,
                      "recovery": None, "projection_status_counts": {}}
            await cur.execute("select authoritative_result from business_mutations where entity_key=%s "
                              "and operation='restore' and entity_type='contract_ledger' and entity_id=%s "
                              "and payload->>'protocol'=%s order by created_at desc limit 1",
                              (ENTITY_KEY, rebuild_id, PROTOCOL))
            mutation = await cur.fetchone()
            if mutation:
                result["recovery"] = receipt(mutation)
                await cur.execute("select status,count(*) as count from business_compute_jobs "
                                  "where audit_id=%s group by status",
                                  (result["recovery"]["audit_id"],))
                result["projection_status_counts"] = {
                    row["status"]: int(row["count"]) for row in await cur.fetchall()
                }
            return result


async def recover_contract_replacement(repository, rebuild_id, *, user, session_id,
                                       idempotency_key, base_revision, impact,
                                       operation_id, diagnostics_id, reauthorize):
    """One atomic input restore; caller must recheck the real current session."""
    from psycopg.types.json import Jsonb

    await require_recovery_actor(repository, user, session_id)
    if (not idempotency_key or not callable(reauthorize)
            or impact.operation != "restore" or impact.entity_type != "contract_ledger"):
        raise RecoveryRejected(400, "source_contract_recovery_request_invalid")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await _require_schema(cur)
            # Unlike a write scope, this fence does not advance any revision on
            # receipt replay. restore_replacement promotes it only for a write.
            await lock_source_import_inputs(cur, org_id=user.org_id)
            await reauthorize()
            await cur.execute("select user_id,actor_session_id,entity_key,entity_type,entity_id,operation,"
                              "base_revision,authoritative_result from business_mutations "
                              "where idempotency_key=%s", (idempotency_key,))
            existing = await cur.fetchone()
            if existing:
                expected = {"user_id": user.user_id, "actor_session_id": session_id,
                            "entity_key": ENTITY_KEY, "entity_type": "contract_ledger",
                            "entity_id": rebuild_id, "operation": "restore", "base_revision": base_revision}
                if any(existing.get(key) != value for key, value in expected.items()):
                    raise RecoveryRejected(409, "source_contract_recovery_idempotency_conflict")
                return {**receipt(existing), "replayed": True}
            await cur.execute("insert into business_revisions(entity_key,revision) values(%s,0) "
                              "on conflict(entity_key) do nothing", (ENTITY_KEY,))
            await cur.execute("select revision from business_revisions where entity_key=%s for update",
                              (ENTITY_KEY,))
            current_revision = int((await cur.fetchone())["revision"])
            if current_revision != base_revision:
                raise RecoveryRejected(409, "source_contract_recovery_revision_conflict")
            await restore_replacement(cur, rebuild_id, user=user)
            await advance_input_revision(cur, DependencyScope(org_id=user.org_id, global_write=True))
            revision = current_revision + 1
            await cur.execute("update business_revisions set revision=%s,updated_at=now() where entity_key=%s",
                              (revision, ENTITY_KEY))
            audit_id = uuid.uuid4().hex
            await cur.execute("""insert into business_mutations(
                audit_id,operation_id,diagnostics_id,user_id,entity_key,client_mutation_id,
                actor_session_id,idempotency_key,operation,entity_type,entity_id,base_revision,
                revision,guard_revisions,payload,impact,revision_scope)
                values(%s,%s,%s,%s,%s,%s,%s,%s,'restore','contract_ledger',%s,%s,%s,
                       '{}'::jsonb,%s,%s,'collection')""",
                (audit_id, operation_id, diagnostics_id, user.user_id, ENTITY_KEY,
                 idempotency_key, session_id, idempotency_key, rebuild_id, base_revision, revision,
                 Jsonb({"protocol": PROTOCOL, "rebuild_id": rebuild_id}), Jsonb(impact.model_dump())))
            queued = await queue_source_contract_projection_jobs(
                cur, impact, audit_id=audit_id, operation_id=operation_id, diagnostics_id=diagnostics_id,
                source_detail="source_contract_recovery", rows_imported=0, rows_skipped=0)
            result = {"protocol": PROTOCOL, "rebuild_id": rebuild_id, "status": "restored",
                      "audit_id": audit_id, "operation_id": operation_id, "diagnostics_id": diagnostics_id,
                      "revision": revision, "requires_reprojection": True, "queued_job_count": len(queued)}
            body = MutationDryRunRequest(operation="restore", entity_type="contract_ledger",
                entity_id=rebuild_id, revision_scope="collection", base_revision=base_revision,
                client_mutation_id=idempotency_key, idempotency_key=idempotency_key, actor_session_id=session_id)
            result["event_sequence"] = await _append_change_event(cur, body=body, user=user,
                audit_id=audit_id, operation_id=operation_id, diagnostics_id=diagnostics_id, revision=revision,
                authoritative={"revision": revision, "invalidation": {"global": True, "project_ids": []}},
                content_hash="", scope_key="__org__")
            await cur.execute("update business_mutations set authoritative_result=%s where audit_id=%s",
                              (Jsonb(result), audit_id))
            # Revocation/account changes while waiting or restoring abort the
            # whole transaction, including journal, jobs, revisions and event.
            await reauthorize()
    return {**result, "replayed": False}

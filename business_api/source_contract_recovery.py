"""Authenticated recovery of one journaled contract import, not a rollback runner.

The original input journal remains private. Existing mutation receipts, import
revision, dependency fence, change events and leased projection jobs own the
business terminal. A lost response is resolved by the same receipt, never by
constructing a new actor, importing a snapshot or bypassing newer manual inputs.
"""

from __future__ import annotations

import uuid

from . import historical_contract_choices as historical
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


def receipt(saved, protocol=PROTOCOL):
    """Explicit allowlist: neither audit payloads nor journal snapshots are public."""
    value = saved["authoritative_result"] or {}
    if value.get("protocol") != protocol:
        raise RecoveryRejected(409, "source_contract_recovery_receipt_unavailable")
    result = {key: value[key] for key in (
        "protocol", "rebuild_id", "status", "audit_id", "operation_id", "diagnostics_id",
        "revision", "event_sequence", "requires_reprojection", "queued_job_count",
    )}
    if protocol == historical.PROTOCOL:
        result["reused_job_ids"] = value["reused_job_ids"]
    return result


async def read_recovery_status(repository, rebuild_id, *, user, protocol=PROTOCOL):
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
                              (ENTITY_KEY, rebuild_id, protocol))
            mutation = await cur.fetchone()
            if mutation:
                result["recovery"] = receipt(mutation, protocol)
                await cur.execute("select status,count(*) as count from business_compute_jobs "
                                  "where audit_id=%s group by status",
                                  (result["recovery"]["audit_id"],))
                result["projection_status_counts"] = {
                    row["status"]: int(row["count"]) for row in await cur.fetchall()
                }
            return result


async def recover_contract_replacement(repository, rebuild_id, *, user, session_id,
                                       idempotency_key, base_revision, impact,
                                       operation_id, diagnostics_id, reauthorize, release_prior_choices=False):
    """One atomic input restore; caller must recheck the real current session."""
    from psycopg.types.json import Jsonb

    protocol = historical.PROTOCOL if release_prior_choices else PROTOCOL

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
                return {**receipt(existing, protocol), "replayed": True}
            await cur.execute("insert into business_revisions(entity_key,revision) values(%s,0) "
                              "on conflict(entity_key) do nothing", (ENTITY_KEY,))
            await cur.execute("select revision from business_revisions where entity_key=%s for update",
                              (ENTITY_KEY,))
            current_revision = int((await cur.fetchone())["revision"])
            if current_revision != base_revision:
                raise RecoveryRejected(409, "source_contract_recovery_revision_conflict")
            if release_prior_choices:
                scope, records, released_hashes = await historical.release_choices(cur, rebuild_id, user.org_id)
            else:
                await restore_replacement(cur, rebuild_id, user=user)
                scope = DependencyScope(org_id=user.org_id, global_write=True)
            await advance_input_revision(cur, scope)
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
                 Jsonb({"protocol": protocol, "rebuild_id": rebuild_id}), Jsonb(impact.model_dump())))
            audit = dict(audit_id=audit_id, operation_id=operation_id, diagnostics_id=diagnostics_id)
            if release_prior_choices:
                reused = await historical.pending_original_jobs(cur, records)
                queued = [] if reused else await historical.queue_choice_refresh(cur, impact, scope, records, **audit)
            else:
                queued = await queue_source_contract_projection_jobs(
                    cur, impact, **audit, source_detail="source_contract_recovery", rows_imported=0, rows_skipped=0)
            result = {"protocol": protocol, "rebuild_id": rebuild_id,
                      "status": "choices_released" if release_prior_choices else "restored",
                      "audit_id": audit_id, "operation_id": operation_id, "diagnostics_id": diagnostics_id,
                      "revision": revision, "requires_reprojection": True, "queued_job_count": len(queued)}
            if release_prior_choices:
                result["released_hashes"] = released_hashes
                result["reused_job_ids"] = reused
            body = MutationDryRunRequest(operation="restore", entity_type="contract_ledger",
                entity_id=rebuild_id, revision_scope="collection", base_revision=base_revision,
                client_mutation_id=idempotency_key, idempotency_key=idempotency_key, actor_session_id=session_id)
            result["event_sequence"] = await _append_change_event(cur, body=body, user=user,
                audit_id=audit_id, operation_id=operation_id, diagnostics_id=diagnostics_id, revision=revision,
                authoritative={"revision": revision, "invalidation": {"global": scope.global_write,
                                "project_ids": list(scope.project_ids)}},
                content_hash="", scope_key="__org__")
            await cur.execute("update business_mutations set authoritative_result=%s where audit_id=%s",
                              (Jsonb(result), audit_id))
            # Revocation/account changes while waiting or restoring abort the
            # whole transaction, including journal, jobs, revisions and event.
            await reauthorize()
    return {**receipt({"authoritative_result": result}, protocol), "replayed": False}


async def run_replacement_job(repository, rebuild_id, *, run_id, job_id, user, session_id, reauthorize):
    """Consume one original ordinary replacement job, never a general queue."""
    from .compute_projection_jobs import run_compute_projection_jobs
    from .import_lifecycle import PostgresImportLifecycleStore
    from .job_control import PostgresJobRuntimeControl
    from .source_contract_import import digest
    from .source_contract_rebuild import ledger_snapshot_hash, replacement_id

    await require_recovery_actor(repository, user, session_id)
    if not callable(reauthorize) or not job_id or str(uuid.UUID(run_id)) != run_id:
        raise RecoveryRejected(400, "source_contract_job_identity_invalid")
    store = PostgresImportLifecycleStore(repository._dsn, connection_pool=repository._pool)

    verified_journal = None

    async def authorize(cur, job):
        nonlocal verified_journal
        await reauthorize()
        await require_recovery_actor(repository, user, session_id)
        saved = await store.load(run_id, org_id=user.org_id, user_id=user.user_id, validation_cursor=cur)
        request = (saved.get("preview_metadata") or {}).get("request") or {}
        parsed = saved.get("parsed_state") or {}
        metadata = parsed.get("source_metadata") or {}
        result = saved.get("result") or {}
        if (saved.get("status") != "succeeded" or request.get("import_type") != "contract_ledger"
                or request.get("source_binding") is not None or request.get("scheduled_authorization") is not None
                or parsed.get("source_kind") != "verified_lark_contract_capture"
                or parsed.get("import_type") != "contract_ledger" or parsed.get("entity_type") != "contract_ledger"
                or result.get("import_type") != "contract_ledger" or result.get("entity_type") != "contract_ledger"
                or (result.get("contract_rebuild") or {}).get("rebuild_id") != rebuild_id
                or metadata.get("mode") != "replace_all_recoverable"
                or metadata.get("historical_contract_reset") is not None
                or replacement_id(metadata) != rebuild_id):
            raise RecoveryRejected(409, "source_contract_job_receipt_unbound")
        expected = result.get("queued_jobs") or []
        types = {row["job_id"]: row["job_type"] for row in expected}
        allowed = {"rebuild_split_rows", "rebuild_vendor_resolution", "recalculate_contract_rollups",
                   "recalculate_supplier_rollups", "recalculate_project_rollups"}
        if (not types or len(types) != len(expected) or job_id not in types or not set(types.values()) <= allowed):
            raise RecoveryRejected(409, "source_contract_job_receipt_unbound")
        snapshot_column = ",before_snapshot" if verified_journal is None else ""
        await cur.execute("select status,source_hash,before_hash,actor_user_id" + snapshot_column + " from business_source_contract_rebuilds "
                          "where org_id=%s and rebuild_id=%s", (user.org_id, rebuild_id))
        journal = await cur.fetchone()
        if (not journal or journal["actor_user_id"] != user.user_id or journal["status"] != "applied" or journal["source_hash"] != metadata["source_hash"]
                or (verified_journal is None and (digest(journal["before_snapshot"]) != journal["before_hash"]
                    or ledger_snapshot_hash(journal["before_snapshot"]) != metadata["expected_ledger_hash"]))
                or (verified_journal is not None and verified_journal != (
                    journal["source_hash"], journal["before_hash"], journal["actor_user_id"], metadata["expected_ledger_hash"]))):
            raise RecoveryRejected(409, "source_contract_job_journal_unbound")
        # Migration 092 makes this original snapshot and all bound identity fields
        # immutable. Cache only its verified hashes for this single request.
        verified_journal = (journal["source_hash"], journal["before_hash"], journal["actor_user_id"], metadata["expected_ledger_hash"])
        await cur.execute("select job.job_id,job.job_type,job.operation_id,job.diagnostics_id,"
                          "coalesce(job.request_scope ? 'source_schedule_import',false) as scheduled "
                          "from business_compute_jobs job join business_mutations mutation "
                          "on mutation.audit_id=job.audit_id where job.audit_id=%s and mutation.user_id=%s "
                          "and mutation.entity_key=%s and mutation.operation='import'",
                          (result.get("audit_id"), user.user_id, ENTITY_KEY))
        rows = await cur.fetchall()
        if (len(rows) != len(types) or {r["job_id"] for r in rows} != set(types)
                or any(r["job_type"] != types[r["job_id"]]
                       or r["operation_id"] != result.get("operation_id")
                       or r["diagnostics_id"] != result.get("diagnostics_id")
                       or r["scheduled"] is not False for r in rows)):
            raise RecoveryRejected(409, "source_contract_job_owner_changed")
        if job is not None and (job.get("job_id") != job_id or job.get("audit_id") != result.get("audit_id")
                or job.get("job_type") != types[job_id]
                or job.get("operation_id") != result.get("operation_id")
                or job.get("diagnostics_id") != result.get("diagnostics_id")
                or "source_schedule_import" in (job.get("request_scope") or {})):
            raise RecoveryRejected(409, "source_contract_job_owner_changed")

    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await authorize(cur, None)
            await cur.execute("select status from business_compute_jobs where job_id=%s", (job_id,))
            state = (await cur.fetchone())["status"]
        await conn.rollback()
        if state in {"succeeded", "done"}:
            return {"status": "succeeded", "rebuild_id": rebuild_id, "run_id": run_id,
                    "job_id": job_id, "execution": None, "already_completed": True}
        response = await run_compute_projection_jobs(conn, max_jobs=1,
            worker_id="ordinary-contract-replacement", target_job_ids=(job_id,),
            control=PostgresJobRuntimeControl(repository._pool), authorize_job=authorize)
        return {"status": "succeeded" if response.attempted == response.completed == 1 and not response.failed else "pending",
                "rebuild_id": rebuild_id, "run_id": run_id, "job_id": job_id,
                "execution": response.model_dump(), "already_completed": False}

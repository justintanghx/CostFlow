"""Bounded candidate invalidation; never remove financial/source/manual payloads."""

import asyncio
import os
import uuid

from psycopg.errors import LockNotAvailable, QueryCanceled
from psycopg.types.json import Jsonb

from .api_nightly_schedule import ApiNightlySchedule, _authorize
from .api_source_staging import require_enabled

FEATURE = "BUSINESS_API_LARK_RECOVERY_ENABLED"
RECOVERY_SECONDS = 2
OWNER_COLUMNS = ("owner_slot_date", "owner_config_revision", "owner_generation", "owner_claim_id")


def claim_identity(claim):
    return (claim.slot_date, claim.config_revision, claim.generation, str(claim.claim_id))


def owner_identity(candidate):
    values = tuple(candidate.get(key) for key in OWNER_COLUMNS)
    return (*values[:3], str(values[3])) if all(value is not None for value in values) else None


async def register_candidate(
    pool, *, candidate_id, batch_id, input_fence, schema_hash, claim, user
):
    """Commit the exact live owner before calculation; hold no locks during work."""
    _authorize(user)
    async with asyncio.timeout(RECOVERY_SECONDS):
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("set local lock_timeout='100ms'")
                await cur.execute("set local statement_timeout='1s'")
                row = await (
                    await cur.execute(
                        "select state from business_api_atomic_batches where batch_id=%s "
                        "and org_id=%s and user_id=%s for update nowait",
                        (batch_id, user.org_id, user.user_id),
                    )
                ).fetchone()
                if not row or row["state"] != "prepared":
                    raise ValueError("api_atomic_batch_changed")
                await ApiNightlySchedule(pool)._active(cur, claim, user)
                await cur.execute(
                    "insert into business_api_publication_candidates "
                    "(candidate_id,batch_id,org_id,user_id,input_fence,schema_hash,"
                    "owner_slot_date,owner_config_revision,owner_generation,owner_claim_id) "
                    "values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        candidate_id,
                        batch_id,
                        user.org_id,
                        user.user_id,
                        input_fence,
                        schema_hash,
                        *claim_identity(claim),
                    ),
                )


def recovery_decision(candidate, batch, config, slot, *, attached):
    """Only durable revocation evidence, never age/lease expiry, authorizes CAS."""
    if candidate["state"] == "published" or batch["state"] == "published" or attached:
        return "retain", "published_or_attached"
    if candidate.get("recovery_receipt") is not None:
        return "already_recovered", "immutable_receipt"
    if candidate["state"] not in {"creating", "prepared"}:
        return "retain", "terminal"
    owner = owner_identity(candidate)
    if owner is None or config is None or slot is None:
        return "retain", "unknown_owner_or_context"
    _, revision, generation, claim_id = owner
    if config["config_revision"] < revision or slot["generation"] < generation:
        return "retain", "inconsistent_owner_context"
    if config["config_revision"] > revision:
        return "recover", "configuration_advanced"
    if slot["generation"] > generation:
        return "recover", "generation_advanced"
    if slot["config_revision"] != revision or str(slot["claim_id"]) != claim_id:
        return "retain", "inconsistent_owner_context"
    if slot["state"] in {"failed", "cancelled"}:
        return "recover", "owner_slot_terminal"
    # Captured is still accepted by the existing publisher's _active contract.
    # An expired running lease may be reclaimed; it is not revocation evidence.
    return "retain", "owner_not_revoked"


async def recover_candidate(pool, *, candidate_id, user, apply=False):
    """Read-only by default. Applying invalidates one proven dead owned attempt.

    No payload scanning or DDL under the gate. NOWAIT locks follow publication's
    org -> batch -> configuration -> slot -> candidate order. Any contention
    leaves the old visible version and all candidate data untouched.
    """
    _authorize(user)
    candidate_id = str(uuid.UUID(str(candidate_id)))
    if apply:
        require_enabled()
        if os.environ.get(FEATURE, "0") != "1":
            raise ValueError("api_candidate_recovery_disabled")
    from .api_paged_publication import ApiInteractiveInputsBusy, _admit_inputs

    try:
        async with asyncio.timeout(RECOVERY_SECONDS):
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    if not apply:
                        await cur.execute("set transaction read only")
                    await cur.execute("set local lock_timeout='100ms'")
                    await cur.execute("set local statement_timeout='1s'")
                    initial = await (
                        await cur.execute(
                            "select batch_id,owner_slot_date from business_api_publication_candidates "
                            "where candidate_id=%s and org_id=%s",
                            (candidate_id, user.org_id),
                        )
                    ).fetchone()
                    if not initial:
                        return {"action": "not_found", "dry_run": not apply}
                    if apply:
                        await _admit_inputs(cur, org_id=user.org_id)
                    lock = " for update nowait" if apply else ""
                    batch = await (
                        await cur.execute(
                            "select state from business_api_atomic_batches where batch_id=%s and org_id=%s"
                            + lock,
                            (initial["batch_id"], user.org_id),
                        )
                    ).fetchone()
                    config = await (
                        await cur.execute(
                            "select config_revision,enabled from business_api_schedules where org_id=%s"
                            + lock,
                            (user.org_id,),
                        )
                    ).fetchone()
                    slot = await (
                        await cur.execute(
                            "select config_revision,generation,claim_id,state,lease_until "
                            "from business_api_schedule_slots where org_id=%s and slot_date=%s"
                            + lock,
                            (user.org_id, initial["owner_slot_date"]),
                        )
                    ).fetchone()
                    candidate = await (
                        await cur.execute(
                            "select candidate_id,batch_id,state,owner_slot_date,owner_config_revision,"
                            "owner_generation,owner_claim_id,recovery_receipt "
                            "from business_api_publication_candidates where candidate_id=%s and org_id=%s"
                            + lock,
                            (candidate_id, user.org_id),
                        )
                    ).fetchone()
                    attached = await (
                        await cur.execute(
                            "select exists(select 1 from pg_class c join pg_namespace n on n.oid=c.relnamespace "
                            "join pg_inherits i on i.inhrelid=c.oid where n.nspname=current_schema() "
                            "and c.relname=any(%s)) as value",
                            (
                                [
                                    "cf_api_" + name + "_" + candidate_id.replace("-", "")
                                    for name in (
                                        "sources",
                                        "leaves",
                                        "leaf_hashes",
                                        "content_hashes",
                                        "row_hashes",
                                    )
                                ],
                            ),
                        )
                    ).fetchone()
                    action, reason = recovery_decision(
                        candidate, batch, config, slot, attached=attached["value"]
                    )
                    result = {
                        "candidate_id": candidate_id,
                        "action": action,
                        "reason": reason,
                        "dry_run": not apply,
                        "payloads_retained": True,
                        "permanent_deletion": False,
                    }
                    if candidate["recovery_receipt"] is not None:
                        result["receipt"] = candidate["recovery_receipt"]
                    if action != "recover" or not apply:
                        return result
                    # Kill switch is checked again immediately before the only write.
                    require_enabled()
                    if os.environ.get(FEATURE, "0") != "1":
                        raise ValueError("api_candidate_recovery_disabled")
                    now = (
                        await (await cur.execute("select clock_timestamp() as value")).fetchone()
                    )["value"]
                    receipt = {
                        "protocol": "api.candidate.recovery.v1",
                        "candidate_id": candidate_id,
                        "reason": reason,
                        "observed_at": now.isoformat(),
                        "owner": [str(value) for value in owner_identity(candidate)],
                        "observed_config_revision": config["config_revision"],
                        "observed_slot_generation": slot["generation"],
                        "observed_slot_claim_id": str(slot["claim_id"]),
                        "observed_slot_state": slot["state"],
                        "payloads_retained": True,
                    }
                    changed = await cur.execute(
                        "update business_api_publication_candidates set state='superseded',"
                        "manifest=coalesce(manifest,%s),result=coalesce(result,'{}'::jsonb),recovery_receipt=%s "
                        "where candidate_id=%s and state=%s and owner_slot_date=%s and owner_config_revision=%s "
                        "and owner_generation=%s and owner_claim_id=%s and recovery_receipt is null",
                        (
                            Jsonb({"protocol": "api.financial.incomplete.v1"}),
                            Jsonb(receipt),
                            candidate_id,
                            candidate["state"],
                            *owner_identity(candidate),
                        ),
                    )
                    if changed.rowcount != 1:
                        raise ValueError("api_candidate_recovery_cas_changed")
                    return result | {"action": "recovered", "receipt": receipt}
    except (LockNotAvailable, QueryCanceled, TimeoutError, ApiInteractiveInputsBusy):
        return {
            "candidate_id": candidate_id,
            "action": "deferred_busy",
            "dry_run": not apply,
            "payloads_retained": True,
            "permanent_deletion": False,
        }


async def recover_pending_candidates(pool, *, user, limit=5):
    """One bounded maintenance slice on a newly claimed night, never idle polling."""
    _authorize(user)
    require_enabled()
    if os.environ.get(FEATURE, "0") != "1":
        raise ValueError("api_candidate_recovery_disabled")
    if not 1 <= limit <= 5:
        raise ValueError("api_candidate_recovery_page_bound")
    try:
        async with asyncio.timeout(RECOVERY_SECONDS):
            async with pool.connection() as conn:
                await conn.execute("set transaction read only")
                await conn.execute("set local statement_timeout='1s'")
                rows = await (
                    await conn.execute(
                        "select candidate_id from business_api_publication_candidates where org_id=%s "
                        "and state in ('creating','prepared') and owner_claim_id is not null "
                        "order by created_at,candidate_id limit %s",
                        (user.org_id, limit),
                    )
                ).fetchall()
    except (LockNotAvailable, QueryCanceled, TimeoutError):
        # Maintenance must yield without failing the already claimed capture.
        # Schema/privilege errors remain visible failures, never a busy success.
        return {
            "action": "deferred_busy",
            "examined": 0,
            "limit": limit,
            "more_possible": True,
            "results": [],
            "permanent_deletion": False,
        }
    results = [
        await recover_candidate(pool, candidate_id=row["candidate_id"], user=user, apply=True)
        for row in rows
    ]
    return {
        "examined": len(rows),
        "limit": limit,
        "more_possible": len(rows) == limit,
        "results": results,
        "permanent_deletion": False,
    }

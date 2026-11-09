"""Durable, default-off nightly capture dispatch; no timer or provider credentials.

A future authorized worker calls claim/heartbeat/finish. This module never calls
the legacy file writers or financial publishers. Capture completion is separate
from dependency preparation and financial publication.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from datetime import date

from psycopg.errors import LockNotAvailable
from psycopg.types.json import Jsonb

from costflow.integrations.lark_api_registry import ApiSyncConfig, registered_sources

from .api_source_staging import require_enabled

LEASE_SECONDS = 120
_CLOCK_LOCK_NAMESPACE = 17222  # CF; a transaction lock, never a new schedule row.


async def _claim_overlap_mutex(cur, org_id: str) -> bool:
    """Serialize full and source claims across processes before lease checks."""
    await cur.execute(
        "select pg_try_advisory_xact_lock(%s, hashtext(%s)) as acquired",
        (_CLOCK_LOCK_NAMESPACE, org_id),
    )
    return bool((await cur.fetchone())["acquired"])


def _authorize(user):
    if user.org_id != "local" or user.role not in {"admin", "super_admin"}:
        raise ValueError("api_schedule_forbidden")


@dataclass(frozen=True)
class ScheduleClaim:
    slot_date: date
    config_revision: int
    generation: int
    claim_id: str
    retry_payload: dict | None = None


class ApiNightlySchedule:
    def __init__(self, pool):
        self.pool = pool

    async def configure(self, config: ApiSyncConfig, *, user):
        """Admin configuration; default-off rows create no work or background timer."""
        _authorize(user)
        if config.enabled:
            require_enabled()
        if (
            not config.dry_run
            and os.environ.get("BUSINESS_API_LARK_ATOMIC_PUBLISH_ENABLED", "0") != "1"
        ):
            raise ValueError("api_schedule_capture_only")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select 1 from pg_timezone_names where name=%s", (config.time_zone,)
                )
                if await cur.fetchone() is None:
                    raise ValueError("api_schedule_unknown_time_zone")
                await cur.execute(
                    "insert into business_api_schedules(org_id) values(%s) on conflict do nothing",
                    (user.org_id,),
                )
                await cur.execute(
                    "select * from business_api_schedules where org_id=%s for update",
                    (user.org_id,),
                )
                row = await cur.fetchone()
                if not config.dry_run and "publish_enabled" not in row:
                    raise ValueError("api_schedule_publication_migration_required")
                current = (
                    row["enabled"],
                    row["time_zone"],
                    row["local_time"].strftime("%H:%M"),
                    row.get("publish_enabled", False),
                )
                if current != (
                    config.enabled,
                    config.time_zone,
                    config.local_time,
                    not config.dry_run,
                ):
                    await cur.execute(
                        "update business_api_schedules set enabled=%s,time_zone=%s,local_time=%s,"
                        "config_revision=config_revision+1,activated_at=clock_timestamp() where org_id=%s",
                        (config.enabled, config.time_zone, config.local_time, user.org_id),
                    )
                    await cur.execute(
                        "update business_api_schedule_slots set state='cancelled',failure_code='config_changed' "
                        "where org_id=%s and state='running'",
                        (user.org_id,),
                    )
                    if "publish_enabled" in row:
                        await cur.execute(
                            "update business_api_schedules set publish_enabled=%s where org_id=%s",
                            (not config.dry_run, user.org_id),
                        )

    async def status(self, *, user):
        """Read the durable full-batch clock without claiming or publishing."""
        _authorize(user)
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select enabled,publish_enabled,time_zone,local_time,config_revision,"
                    "activated_at from business_api_schedules where org_id=%s",
                    (user.org_id,))
                config = await cur.fetchone()
                await cur.execute(
                    "select slot_date,state,config_revision,generation,failure_code "
                    "from business_api_schedule_slots where org_id=%s "
                    "order by slot_date desc limit 1", (user.org_id,))
                slot = await cur.fetchone()
                return {"configured": config is not None,
                        "config": dict(config) if config else None,
                        "latest_slot": dict(slot) if slot else None}

    async def claim(self, *, user) -> ScheduleClaim | None:
        """Coalesce missed nights into latest due slot, with DB-clock fencing.

        No catch-up precedes activation. One running slot per organization. An
        expired worker retries the same slot up to three times; a restart never
        replays a captured/failed slot or an entire missed-night backlog.
        """
        _authorize(user)
        require_enabled()
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                # Ordinary not-due/completed polling must not lock (and dirty)
                # the config tuple. The authoritative claim below rechecks all
                # conditions under locks only when a slot may need work.
                await cur.execute(
                    """with config as materialized (
                  select c.*,clock_timestamp() as observed from business_api_schedules c where org_id=%s),
                due as (select *,case when (observed at time zone time_zone)::time>=local_time
                  then (observed at time zone time_zone)::date else (observed at time zone time_zone)::date-1 end as due_date
                  from config)
                select 1 from due where enabled and (due_date+local_time) at time zone time_zone between activated_at and observed
                  and not exists(select 1 from business_api_schedule_slots s where s.org_id=due.org_id and s.state='running' and s.lease_until>observed)
                  and not exists(select 1 from business_api_schedule_slots s where s.org_id=due.org_id and s.slot_date=due.due_date and s.state<>'running')""",
                    (user.org_id,),
                )
                if await cur.fetchone() is None:
                    return None
                await cur.execute(
                    "select *,clock_timestamp() as db_now from business_api_schedules where org_id=%s for update",
                    (user.org_id,),
                )
                config = await cur.fetchone()
                if config is None or not config["enabled"]:
                    return None
                await cur.execute(
                    "select (case when (clock_timestamp() at time zone time_zone)::time >= local_time "
                    "then (clock_timestamp() at time zone time_zone)::date "
                    "else (clock_timestamp() at time zone time_zone)::date-1 end) as slot_date "
                    "from business_api_schedules where org_id=%s",
                    (user.org_id,),
                )
                slot_date = (await cur.fetchone())["slot_date"]
                await cur.execute(
                    "select (%s::date+%s::time) at time zone %s as due_at",
                    (slot_date, config["local_time"], config["time_zone"]),
                )
                due_at = (await cur.fetchone())["due_at"]
                if due_at < config["activated_at"] or due_at > config["db_now"]:
                    return None
                # A shared transaction lock serializes claim decisions across
                # processes. The durable leases, not runtime flags, decide
                # whether either clock may begin its overlapping source set.
                if not await _claim_overlap_mutex(cur, user.org_id):
                    return None
                await cur.execute(
                    "select to_regclass(format('%I.business_api_source_schedule_slots', "
                    "current_schema())) as source_slots"
                )
                if (await cur.fetchone())["source_slots"] is not None:
                    # A publisher holds its running slot through commit. Even
                    # an expired visible lease must not let this claim pass a
                    # publication that already checked its owner but has not
                    # committed. NOWAIT avoids a cross-clock lock cycle.
                    try:
                        async with conn.transaction():
                            await cur.execute(
                                "select lease_until>clock_timestamp() as live "
                                "from business_api_source_schedule_slots "
                                "where org_id=%s and state='running' for update nowait",
                                (user.org_id,),
                            )
                            source_slots = await cur.fetchall()
                    except LockNotAvailable:
                        return None
                    if any(slot["live"] for slot in source_slots):
                        return None
                await cur.execute(
                    "select * from business_api_schedule_slots where org_id=%s and state='running' for update",
                    (user.org_id,),
                )
                for active in await cur.fetchall():
                    if active["lease_until"] > config["db_now"]:
                        return None
                    if active["slot_date"] != slot_date:
                        await cur.execute(
                            "update business_api_schedule_slots set state='failed',failure_code='missed_window' "
                            + (",retry_payload=null " if "retry_payload" in active else "")
                            + "where org_id=%s and slot_date=%s",
                            (user.org_id, active["slot_date"]),
                        )
                await cur.execute(
                    "select * from business_api_schedule_slots where org_id=%s and slot_date=%s for update",
                    (user.org_id, slot_date),
                )
                previous = await cur.fetchone()
                if previous:
                    if previous["state"] != "running":
                        return None
                    if previous["generation"] >= 3:
                        await cur.execute(
                            "update business_api_schedule_slots set state='failed',failure_code='attempt_limit' "
                            + (",retry_payload=null " if "retry_payload" in previous else "")
                            + "where org_id=%s and slot_date=%s",
                            (user.org_id, slot_date),
                        )
                        return None
                generation = previous["generation"] + 1 if previous else 1
                claim_id = str(uuid.uuid4())
                await cur.execute(
                    "insert into business_api_schedule_slots(org_id,slot_date,due_at,config_revision,state,generation,lease_until,claim_id) "
                    "values(%s,%s,%s,%s,'running',%s,clock_timestamp()+(%s * interval '1 second'),%s) "
                    "on conflict(org_id,slot_date) do update set generation=excluded.generation,"
                    "claim_id=excluded.claim_id,lease_until=excluded.lease_until",
                    (
                        user.org_id,
                        slot_date,
                        due_at,
                        config["config_revision"],
                        generation,
                        LEASE_SECONDS,
                        claim_id,
                    ),
                )
                return ScheduleClaim(
                    slot_date,
                    config["config_revision"],
                    generation,
                    claim_id,
                    previous.get("retry_payload") if previous else None,
                )

    async def _active(self, cur, claim, user, *, lock=True):
        require_enabled()
        _authorize(user)
        await cur.execute(
            "select * from business_api_schedules where org_id=%s"
            + (" for update" if lock else ""),
            (user.org_id,),
        )
        config = await cur.fetchone()
        if (
            not config
            or not config["enabled"]
            or config["config_revision"] != claim.config_revision
        ):
            raise ValueError("api_schedule_config_changed")
        await cur.execute(
            "select *,lease_until>clock_timestamp() as live from business_api_schedule_slots "
            "where org_id=%s and slot_date=%s" + (" for update" if lock else ""),
            (user.org_id, claim.slot_date),
        )
        row = await cur.fetchone()
        if (
            not row
            or row["generation"] != claim.generation
            or str(row["claim_id"]) != claim.claim_id
        ):
            raise ValueError("api_schedule_stale_claim")
        if row["state"] not in {"running", "captured"} or (
            row["state"] == "running" and not row["live"]
        ):
            raise ValueError("api_schedule_claim_expired")
        return row

    async def heartbeat(self, claim: ScheduleClaim, *, user):
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row = await self._active(cur, claim, user)
                if row["state"] != "running":
                    raise ValueError("api_schedule_already_finished")
                await cur.execute(
                    "update business_api_schedule_slots set lease_until=clock_timestamp()+(%s * interval '1 second') "
                    "where org_id=%s and slot_date=%s",
                    (LEASE_SECONDS, user.org_id, claim.slot_date),
                )

    async def finish(self, claim: ScheduleClaim, *, user, snapshots: dict[str, str] | None = None, failure_code=None):
        """Record all registered capture hashes, or a sanitized failed outcome.

        Hashes attest capture only. They do not prove schema/financial correctness.
        Repeating the same successful receipt is idempotent; changed receipts fail.
        """
        snapshots = dict(snapshots) if snapshots is not None else None
        if failure_code is not None:
            from .api_storage_admission import STORAGE_FAILURE_CODES

            if failure_code not in STORAGE_FAILURE_CODES or snapshots is not None:
                raise ValueError("api_schedule_failure_code_invalid")
        if snapshots is not None and (
            set(snapshots) != {source.source_id for source in registered_sources()}
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in snapshots.values()
            )
        ):
            raise ValueError("api_schedule_incomplete_capture")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row = await self._active(cur, claim, user)
                if row["state"] == "captured":
                    if row["capture_manifest"] != snapshots:
                        raise ValueError("api_schedule_receipt_changed")
                    return
                require_enabled()
                await cur.execute(
                    "update business_api_schedule_slots set state=%s,capture_manifest=%s,failure_code=%s "
                    + (",retry_payload=null " if "retry_payload" in row else "")
                    + "where org_id=%s and slot_date=%s",
                    (
                        "captured" if snapshots is not None else "failed",
                        Jsonb(snapshots) if snapshots is not None else None,
                        None if snapshots is not None else failure_code or "capture_failed",
                        user.org_id,
                        claim.slot_date,
                    ),
                )

    async def requeue(self, claim: ScheduleClaim, *, user, captured):
        """Fresh claim/fence retries the same bounded capture over latest edits."""
        from .api_source_staging import encoded

        keys = ("protocol", "business_sources", "business_receipts", "flow_runs", "mapper_version")
        if not isinstance(captured, dict) or any(key not in captured for key in keys):
            raise ValueError("api_retry_capture_incomplete")
        payload = {key: captured[key] for key in keys}
        if len(encoded(payload)) > 2 * 1024 * 1024:
            raise ValueError("api_retry_capture_byte_bound")
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                row = await self._active(cur, claim, user)
                if row["state"] != "running" or "retry_payload" not in row:
                    raise ValueError("api_retry_migration_or_state_missing")
                await cur.execute(
                    "update business_api_schedule_slots set retry_payload=%s,"
                    "lease_until=clock_timestamp()+interval '1 second',failure_code='inputs_changed' "
                    "where org_id=%s and slot_date=%s",
                    (Jsonb(payload), user.org_id, claim.slot_date),
                )

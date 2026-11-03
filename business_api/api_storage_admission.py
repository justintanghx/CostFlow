"""Default fail-closed disk admission; no cleanup or remote host assumptions."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from costflow.integrations.lark_api_capture import CaptureError

from .api_source_staging import digest

GIB = 1024**3
FLOOR_BYTES = 4 * GIB
BUDGETS = {"capture": 2 * GIB, "candidate": 6 * GIB, "preview": 2 * GIB}
MAX_AGE = timedelta(seconds=60)
STORAGE_FAILURE_CODES = frozenset(
    {
        "api_storage_observation_missing",
        "api_storage_observation_invalid",
        "api_storage_target_mismatch",
        "api_storage_observation_stale",
        "api_storage_admission_busy",
        "api_storage_owner_closed_or_volume_changed",
        "api_storage_insufficient_headroom",
        "api_storage_backend_full",
        "api_storage_failed",
    }
)


class ApiStorageUnavailable(CaptureError):
    """Abort this attempt, keep the current publication; no cleanup implied."""


def storage_error(error):
    value = str(error)
    return value if value in STORAGE_FAILURE_CODES else "api_storage_failed"


async def database_target(cur):
    await cur.execute(
        "select current_database() as db,current_schema() as schema,"
        "inet_server_addr()::text as address,inet_server_port() as port"
    )
    return digest(dict(await cur.fetchone()))


async def observe_capacity(cur):
    """Consume an already-operated, protected host measurement; never collect secrets.

    This module neither installs an observer nor changes host permissions. WAL,
    data, and query temporary storage must be covered by the measured volume;
    separate-volume deployments need a separately qualified observer contract.
    """
    location = os.environ.get("BUSINESS_API_LARK_STORAGE_OBSERVATION_FILE", "")
    if not location:
        raise ApiStorageUnavailable("api_storage_observation_missing")
    try:
        with Path(location).open("rb") as stream:
            blob = stream.read(4097)
        if len(blob) > 4096:
            raise ValueError("bound")
        observation = json.loads(blob)
        if set(observation) != {
            "protocol",
            "target",
            "volume_id",
            "free_bytes",
            "observed_at",
            "covers_wal_and_temp",
        }:
            raise ValueError("shape")
        observed = datetime.fromisoformat(observation["observed_at"])
        if (
            observation["protocol"] != "api.storage.observation.v1"
            or observed.tzinfo is None
            or observation["covers_wal_and_temp"] is not True
            or not isinstance(observation["volume_id"], str)
            or not 1 <= len(observation["volume_id"].encode()) <= 200
            or type(observation["free_bytes"]) is not int
            or observation["free_bytes"] < 0
        ):
            raise ValueError("value")
    except (OSError, ValueError, TypeError, KeyError):
        raise ApiStorageUnavailable("api_storage_observation_invalid") from None
    if observation["target"] != await database_target(cur):
        raise ApiStorageUnavailable("api_storage_target_mismatch")
    return observation | {"observed_at": observed}


async def admit_storage(cur, *, kind, owner_id):
    if (
        kind not in BUDGETS
        or not isinstance(owner_id, str)
        or not 1 <= len(owner_id.encode()) <= 100
    ):
        raise ValueError("api_storage_owner_invalid")
    observation = await observe_capacity(cur)
    await cur.execute("select clock_timestamp() as now")
    now = (await cur.fetchone())["now"]
    observed = observation["observed_at"].astimezone(UTC)
    if not now - MAX_AGE <= observed <= now:
        raise ApiStorageUnavailable("api_storage_observation_stale")
    await cur.execute(
        "select * from business_api_storage_admissions where org_id='local' and owner_kind=%s and owner_id=%s",
        (kind, owner_id),
    )
    previous = await cur.fetchone()
    if previous is None:
        # Only allocation needs serialization. Existing owners perform read
        # checks without contending with page writes or their own heartbeat.
        await cur.execute(
            "select pg_try_advisory_xact_lock(hashtextextended(%s,0)) as acquired",
            ("costflow-api-storage:local:allocation",),
        )
        if not (await cur.fetchone())["acquired"]:
            raise ApiStorageUnavailable("api_storage_admission_busy")
        await cur.execute(
            "select * from business_api_storage_admissions where org_id='local' and owner_kind=%s and owner_id=%s",
            (kind, owner_id),
        )
        previous = await cur.fetchone()
    if previous and (
        previous["completed_at"] is not None or previous["volume_id"] != observation["volume_id"]
    ):
        raise ApiStorageUnavailable("api_storage_owner_closed_or_volume_changed")
    await cur.execute(
        "select exists(select 1 from business_api_storage_admissions where completed_at is null and volume_id<>%s) as changed",
        (observation["volume_id"],),
    )
    if (await cur.fetchone())["changed"]:
        raise ApiStorageUnavailable("api_storage_owner_closed_or_volume_changed")
    await cur.execute(
        "select coalesce(sum(reserved_bytes),0) as bytes from business_api_storage_admissions "
        "where volume_id=%s and (completed_at is null or completed_at>=%s)",
        (observation["volume_id"], observed),
    )
    reserved = int((await cur.fetchone())["bytes"])
    required = reserved + (0 if previous else BUDGETS[kind]) + FLOOR_BYTES
    if observation["free_bytes"] < required:
        raise ApiStorageUnavailable("api_storage_insufficient_headroom")
    if previous is None:
        await cur.execute(
            "insert into business_api_storage_admissions(org_id,owner_kind,owner_id,volume_id,reserved_bytes) "
            "values('local',%s,%s,%s,%s)",
            (kind, owner_id, observation["volume_id"], BUDGETS[kind]),
        )
    return {
        "owner_kind": kind,
        "reserved_bytes": BUDGETS[kind],
        "free_bytes": observation["free_bytes"],
    }


async def check_storage(pool, *, kind, owner_id):
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            return await admit_storage(cur, kind=kind, owner_id=owner_id)


async def complete_storage(pool, *, kind, owner_id):
    # Only call after the writer has closed/drained or a final publish committed.
    # A crash leaves an active reservation: age or lease expiry is insufficient.
    async with pool.connection() as conn:
        await conn.execute(
            "update business_api_storage_admissions set completed_at=clock_timestamp() "
            "where org_id='local' and owner_kind=%s and owner_id=%s and completed_at is null",
            (kind, owner_id),
        )


async def complete_published_capture_storage(cur, *, batch_id, org_id, user_id):
    """Close a drained capture reservation at the final publication boundary.

    Use the publisher's cursor after all source/computation/receipt writes.
    Rollback restores the active reservation with the source transaction. A
    fresh host observation must postdate completion before admission stops
    charging it. Retained capture/source bytes are untouched.
    """
    import uuid

    try:
        valid_batch = str(uuid.UUID(batch_id)) == batch_id
    except (TypeError, ValueError, AttributeError):
        valid_batch = False
    if (not valid_batch or org_id != "local" or not isinstance(user_id, str)
            or not 1 <= len(user_id) <= 200):
        raise CaptureError("api_storage_publication_identity_invalid")
    await cur.execute(
        "select c.run_id::text as run_id from business_api_atomic_batches b "
        "join business_api_capture_runs c on c.org_id=b.org_id "
        "and c.run_id::text=b.prepared_payload->'run'->>'run_id' "
        "join business_source_refresh_runs r on r.org_id=c.org_id and r.run_id=c.run_id "
        "join business_source_refresh_heads h on h.org_id=r.org_id and h.source_key=r.source_key "
        "join source_import_batches i on i.source_batch_id=c.result->>'source_batch_id' "
        "and i.source_key=r.source_key and i.raw_json->>'run_id'=c.run_id::text "
        "join business_mutations m on m.audit_id::text=r.state->>'audit_id' "
        "and m.user_id=b.user_id and m.entity_type='source_rows' and m.entity_id=r.source_key "
        "where b.batch_id=%s and b.org_id=%s and b.user_id=%s and b.state='published' "
        "and b.prepared_payload->>'protocol' in "
        "('api.speed.initial-source.v1','api.source.scoped.payment.v1') "
        "and c.state='source_committed' and r.state->>'status'='succeeded' "
        "and coalesce(h.active_run_id::text,'')<>c.run_id::text "
        "and r.source_key in ('speed_lark','payment_lark') "
        "and r.state->>'source_batch_id'=c.result->>'source_batch_id'",
        (batch_id, org_id, user_id),
    )
    committed = await cur.fetchone()
    if committed is None:
        raise CaptureError("api_storage_committed_capture_unverified")
    await cur.execute(
        "update business_api_storage_admissions set completed_at=clock_timestamp() "
        "where org_id=%s and owner_kind='capture' and owner_id=%s and completed_at is null",
        (org_id, committed["run_id"]),
    )
    return cur.rowcount

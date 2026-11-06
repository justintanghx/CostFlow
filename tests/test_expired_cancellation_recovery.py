"""Cancel-request transport tests and real PostgreSQL lease/transaction boundaries.

The recording cursor tests prove only parameter forwarding and error propagation.
The PostgreSQL tests require the existing explicitly bound disposable test schema.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from business_api.job_control import finalize_expired_cancellations
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def _run_immediate(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    finally:
        coroutine.close()
    raise AssertionError("recording cursor unexpectedly yielded")


@pytest.mark.parametrize("targets,params", [((), ()), ((" job-a ", "job-b"), (["job-a", "job-b"],))])
def test_expired_cancel_targets_are_forwarded_as_parameters(targets, params):
    calls = []

    class Cursor:
        async def execute(self, statement, parameters=()):
            calls.append((statement, parameters))

    _run_immediate(finalize_expired_cancellations(Cursor(), target_job_ids=targets))
    assert len(calls) == 1
    assert calls[0][1] == params
    assert all(target.strip() not in calls[0][0] for target in targets)


def test_expired_cancel_database_error_is_not_swallowed():
    error = RuntimeError("synthetic cancellation write failure")

    class Cursor:
        async def execute(self, _statement, _parameters=()):
            raise error

    with pytest.raises(RuntimeError) as raised:
        _run_immediate(finalize_expired_cancellations(Cursor()))
    assert raised.value is error


async def _seed_job(conn, job_id, *, status="running", lease_seconds=-60, requested=True):
    from psycopg.types.json import Jsonb

    await conn.execute(
        """insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,
          entity_key,operation,entity_type,base_revision,revision,payload)
          values(%s,%s,'synthetic-cancel','test-user',%s,'upsert','project_profile',0,1,%s)""",
        (job_id, job_id, job_id, Jsonb({"reason": "retained synthetic audit"})),
    )
    now = datetime.now(UTC)
    await conn.execute(
        """insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,
          job_type,status,attempts,max_attempts,lease_owner,lease_token,lease_expires_at,
          cancel_requested_at,cancel_requested_by,last_error,request_payload)
          values(%s,%s,%s,'synthetic-cancel','recalculate_project_rollups',%s,1,3,
            'old-worker',%s,%s,%s,%s,'original compute error',%s)""",
        (job_id, job_id, job_id, status, f"lease-{job_id}",
         None if lease_seconds is None else now + timedelta(seconds=lease_seconds),
         now - timedelta(minutes=2) if requested else None,
         "test-user" if requested else "", Jsonb({"cancel_reason": "user stopped this job"})),
    )


async def _rows(conn):
    return {row["job_id"]: row for row in await (
        await conn.execute("select * from business_compute_jobs order by job_id")
    ).fetchall()}


def test_postgres_expired_cancel_is_targeted_atomic_and_preserves_history(postgres_dsn):
    async def scenario():
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as conn:
            await conn.execute("set statement_timeout='5s'")
            await _seed_job(conn, "expired-running")
            await _seed_job(conn, "expired-leased", status="leased")
            await _seed_job(conn, "active", lease_seconds=3600)
            await _seed_job(conn, "unknown-lease", lease_seconds=None)
            await _seed_job(conn, "retryable", requested=False)
            await _seed_job(conn, "queued", status="queued")
            await _seed_job(conn, "terminal", status="dead")
            await _seed_job(conn, "outside-target")
            await conn.commit()
            before = await _rows(conn)
            audit_before = await (await conn.execute(
                "select * from business_mutations order by audit_id"
            )).fetchall()
            targets = tuple(job_id for job_id in before if job_id != "outside-target")
            async with conn.cursor() as cur:
                await finalize_expired_cancellations(cur, target_job_ids=targets)
            await conn.rollback()
            assert await _rows(conn) == before

            async with conn.cursor() as cur:
                await finalize_expired_cancellations(cur, target_job_ids=targets)
            await conn.commit()
            after = await _rows(conn)
            for job_id, original in before.items():
                if job_id not in {"expired-running", "expired-leased"}:
                    assert after[job_id] == original
                    continue
                row = after[job_id]
                assert row["status"] == row["progress_stage"] == "cancelled"
                assert all(row[key] is None for key in ("lease_owner", "lease_token", "lease_expires_at"))
                assert row["cancelled_at"] and row["finished_at"] and row["heartbeat_at"]
                for key in ("audit_id", "operation_id", "diagnostics_id", "cancel_requested_at",
                            "cancel_requested_by", "last_error", "request_payload", "attempts"):
                    assert row[key] == original[key]
            assert await (await conn.execute(
                "select * from business_mutations order by audit_id"
            )).fetchall() == audit_before

            async with conn.cursor() as cur:
                await finalize_expired_cancellations(cur, target_job_ids=targets)
            assert await _rows(conn) == after
            async with conn.cursor() as cur:
                await finalize_expired_cancellations(cur)
            assert (await _rows(conn))["outside-target"]["status"] == "cancelled"

    _run_async(scenario())


@pytest.mark.parametrize("renewal_commits", [True, False])
def test_postgres_locked_renewal_is_skipped_then_rechecked(postgres_dsn, renewal_commits):
    async def scenario():
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as owner:
            await _seed_job(owner, "renewing")
            await owner.commit()
            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as cleaner:
                await cleaner.execute("set statement_timeout='5s'")
                await cleaner.execute("set lock_timeout='1s'")
                await cleaner.commit()
                # Connection A holds the renewal row lock. B must neither wait
                # for A nor cancel the old committed lease it can still see.
                await owner.execute(
                    "update business_compute_jobs set lease_expires_at=clock_timestamp()+interval '1 hour' "
                    "where job_id='renewing' and status in ('leased','running') and lease_token='lease-renewing'"
                )
                async with cleaner.cursor() as cur:
                    await asyncio.wait_for(finalize_expired_cancellations(cur), 2)
                    assert cur.rowcount == 0
                await cleaner.commit()
                if renewal_commits:
                    await owner.commit()
                else:
                    await owner.rollback()
                async with cleaner.cursor() as cur:
                    await finalize_expired_cancellations(cur)
                await cleaner.commit()
                row = (await _rows(cleaner))["renewing"]
                assert row["status"] == ("running" if renewal_commits else "cancelled")
                assert row["last_error"] == "original compute error"
                if not renewal_commits:
                    # The abandoned worker cannot renew its token after cleanup.
                    renewed = await owner.execute(
                        "update business_compute_jobs set lease_expires_at=clock_timestamp()+interval '1 hour' "
                        "where job_id='renewing' and status in ('leased','running') and lease_token='lease-renewing'"
                    )
                    assert renewed.rowcount == 0

    _run_async(scenario())

"""Progress remains durable on every boundary without redundant lease rewrites."""
from __future__ import annotations

import asyncio

import pytest

from business_api import job_control
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn

@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("workers", [1, 2, 5])
def test_progress_does_not_postpone_renewal_or_skip_cancel_and_owner_checks(postgres_dsn, monkeypatch, workers):
    clock = [1000.0]
    monkeypatch.setattr(job_control, "monotonic", lambda: clock[0])

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        controls = [job_control.PostgresJobRuntimeControl(repo._pool, lease_seconds=60) for _ in range(workers)]
        jobs = [{"job_id": f"checkpoint-{i}", "lease_token": f"owner-{i}"} for i in range(workers)]

        async def states():
            async with repo._pool.connection() as c:
                return await (await c.execute(
                    "select job_id,lease_expires_at,heartbeat_at,progress_stage,progress_current,"
                    "progress_total,status from business_compute_jobs order by job_id"
                )).fetchall()

        async def checkpoints(current):
            return await asyncio.gather(*(control.checkpoint(job, stage="project", current=current, total=100)
                                          for control, job in zip(controls, jobs, strict=True)))

        try:
            async with repo._pool.connection() as c:
                for job in jobs:
                    await _queue_job(c, job["job_id"], ["project-1"], status="running",
                                     job_type="rebuild_split_rows")
                    await c.execute("update business_compute_jobs set lease_token=%s where job_id=%s",
                                    (job["lease_token"], job["job_id"]))
            assert await checkpoints(0) == [False] * workers
            first = await states()
            for current in (1, 25, 99):
                clock[0] += 5
                assert await checkpoints(current) == [False] * workers
                observed = await states()
                assert all(row["progress_current"] == current for row in observed)
                assert all(row["progress_stage"] == "project" and row["progress_total"] == 100 for row in observed)
                assert [row["lease_expires_at"] for row in observed] == [row["lease_expires_at"] for row in first]
                assert all(row["heartbeat_at"] >= before["heartbeat_at"] for row, before in zip(observed, first, strict=True))
            clock[0] = 1021
            assert await checkpoints(100) == [False] * workers
            renewed = await states()
            assert all(row["lease_expires_at"] > before["lease_expires_at"] for row, before in zip(renewed, first, strict=True))
            # A cancellation committed by another connection is read at the very next boundary.
            async with repo._pool.connection() as c:
                await c.execute("update business_compute_jobs set cancel_requested_at=now() where job_id=%s",
                                (jobs[0]["job_id"],))
            assert await controls[0].checkpoint(jobs[0], stage="next", current=1, total=2)
            assert (await states())[0]["status"] == "running", "do not finalize before domain rollback"
            # Replay remains cancelled; completion is still a separate conditional operation.
            assert await controls[0].checkpoint(jobs[0], stage="next", current=2, total=2)
            await controls[0].finalize_cancelled(jobs[0])
            assert (await states())[0]["status"] == "cancelled"
            for control, job in zip(controls[1:], jobs[1:], strict=True):
                async with repo._pool.connection() as c:
                    await c.execute("update business_compute_jobs set lease_expires_at=now()-interval '1 second',"
                                    "lease_token='replacement' where job_id=%s", (job["job_id"],))
                with pytest.raises(RuntimeError, match="lease was lost"):
                    await control.checkpoint(job, stage="stale", current=0, total=1)
                replacement = {**job, "lease_token": "replacement"}
                assert await control.checkpoint(replacement, stage="reclaimed", current=1, total=1) is False
        finally:
            await repo._pool.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("wait_at", ["pool", "row"])
def test_checkpoint_wait_cannot_return_with_expired_unrenewed_lease(postgres_dsn, monkeypatch, wait_at):
    from psycopg import AsyncCursor

    clock = [1000.0]
    monkeypatch.setattr(job_control, "monotonic", lambda: clock[0])

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        control = job_control.PostgresJobRuntimeControl(repo._pool, lease_seconds=60)
        job = {"job_id": "wait-job", "lease_token": "owner"}
        try:
            async with repo._pool.connection() as c:
                await _queue_job(c, job["job_id"], ["project-1"], status="running")
                await c.execute("update business_compute_jobs set lease_token='owner' where job_id='wait-job'")
            await control.checkpoint(job, stage="before", current=0, total=2)
            clock[0] = 1010
            if wait_at == "pool":
                acquire = repo._pool.acquire

                async def delayed_acquire():
                    async with repo._pool.connection() as c:
                        await c.execute("update business_compute_jobs set lease_expires_at=clock_timestamp()-interval '1 second' "
                                        "where job_id='wait-job'")
                    clock[0] = 1021
                    return await acquire()

                monkeypatch.setattr(repo._pool, "acquire", delayed_acquire)
                assert await control.checkpoint(job, stage="after", current=1, total=2) is False
            else:
                entered = asyncio.Event()
                execute = AsyncCursor.execute

                async def observed(cur, query, params=None, **kwargs):
                    if "set progress_stage=%s" in str(query):
                        entered.set()
                    return await execute(cur, query, params, **kwargs)

                monkeypatch.setattr(AsyncCursor, "execute", observed)
                async with repo._pool.connection() as blocker:
                    await blocker.execute("update business_compute_jobs set lease_expires_at=clock_timestamp()-interval '1 second' "
                                          "where job_id='wait-job'")
                    task = asyncio.create_task(control.checkpoint(job, stage="after", current=1, total=2))
                    try:
                        await asyncio.wait_for(entered.wait(), 3)
                        clock[0] = 1021
                        await blocker.commit()
                        assert await asyncio.wait_for(task, 3) is False
                    finally:
                        if not task.done():
                            task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            async with repo._pool.connection() as c:
                row = await (await c.execute("select lease_expires_at>clock_timestamp() as valid,progress_current "
                                             "from business_compute_jobs where job_id='wait-job'")).fetchone()
                assert row == {"valid": True, "progress_current": 1}
        finally:
            await repo._pool.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_failed_checkpoint_commit_does_not_cache_renewal_and_reclaimed_owner_is_rejected(postgres_dsn, monkeypatch):
    from psycopg import AsyncConnection

    from business_api.compute_projection_jobs import claim_compute_job

    clock = [1000.0]
    monkeypatch.setattr(job_control, "monotonic", lambda: clock[0])

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        control = job_control.PostgresJobRuntimeControl(repo._pool, lease_seconds=60)
        job = {"job_id": "retry-job", "lease_token": "owner"}
        try:
            async with repo._pool.connection() as c:
                await _queue_job(c, job["job_id"], ["project-1"], status="running")
                await c.execute("update business_compute_jobs set lease_token='owner' where job_id='retry-job'")
            original_commit = AsyncConnection.commit
            fail = [True]

            async def fail_once(c):
                if fail[0]:
                    fail[0] = False
                    raise RuntimeError("synthetic checkpoint commit failure")
                return await original_commit(c)

            with monkeypatch.context() as patch:
                patch.setattr(AsyncConnection, "commit", fail_once)
                with pytest.raises(RuntimeError, match="synthetic checkpoint commit failure"):
                    await control.checkpoint(job, stage="failed", current=1, total=3)
            assert control._identity(job) not in control._renew_after
            async with repo._pool.connection() as c:
                row = await (await c.execute("select progress_stage from business_compute_jobs where job_id='retry-job'")).fetchone()
                assert row["progress_stage"] == "queued", "progress must roll back with the failed control transaction"
            assert await control.checkpoint(job, stage="retry", current=1, total=3) is False
            deadline = control._renew_after[control._identity(job)]
            clock[0] = 1010
            assert await control.observe_cancellation(job) is False
            assert control._renew_after[control._identity(job)] == deadline
            clock[0] = 1021
            assert await control.observe_cancellation(job) is False
            assert control._renew_after[control._identity(job)] > deadline
            async with repo._pool.connection() as c:
                await c.execute("update business_compute_jobs set lease_expires_at=clock_timestamp()-interval '1 second' "
                                "where job_id='retry-job'")
            async with repo._pool.connection() as c:
                async with c.cursor() as cur:
                    replacement = await claim_compute_job(cur, worker_id="replacement-worker", target_job_id=job["job_id"])
            assert replacement and replacement["lease_token"] != job["lease_token"]
            with pytest.raises(RuntimeError, match="lease was lost"):
                await control.checkpoint(job, stage="stale", current=3, total=3)
            assert await control.checkpoint(replacement, stage="reclaimed", current=2, total=3) is False
        finally:
            await repo._pool.close()

    asyncio.run(scenario())

"""Fixed-arrival admission for project publication and later record-only inputs."""
import pytest

from business_api.compute_projection_jobs import claim_compute_job
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn

@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("publication_type", ["recalculate_project_rollups", "materialize_project_facts"])
@pytest.mark.parametrize("source,record,status,blocks", [
    ("ramp", "published-2", "queued", True),
    ("ramp", "published-2", "failed", True),
    ("speed_lark", "published-2", "queued", False),
    ("speed_lark_mapped", "published-2", "queued", True),
    ("ramp", "unrelated", "queued", False),
    ("ramp", "published-2", "cancelled", False),
    ("ramp", "published-2", "dead", False),
    ("ramp", "published-2", "exhausted", False),
    ("ramp", "published-2", "cancel_requested", False),
    ("ramp", "published-2", "expired", True),
])
def test_old_publisher_yields_to_later_sibling_input(postgres_dsn, source, record, status, blocks, publication_type):
    async def run():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repo)
            async with repo._pool.connection() as c:
                input_source = "speed_lark" if source == "speed_lark_mapped" else source
                if source == "speed_lark_mapped":
                    await c.execute("insert into business_flow_projection_leaf_rows "
                        "(org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,recognized_project_id,output_revision) "
                        "select org_id,'speed_lark',record_key,record_id+100000,row_id||'-speed',0,0,true,recognized_project_id,output_revision "
                        "from business_flow_projection_leaf_rows where source_key='ramp' and record_key='published-2'")
                await _queue_job(c, "older-publisher", ["project-1"], age=10, job_type=publication_type, request_scope={
                    "scope_version": 2, "scope_kind": "records", "write_project_ids": ["project-1"],
                    "source_records": [{"source_key": "ramp", "record_key": "published-1"}]})
                await _queue_job(c, "later-note-input", [], status={"exhausted": "failed", "cancel_requested": "queued", "expired": "running"}.get(status, status), job_type="rebuild_split_rows", request_scope={
                    "scope_version": 2, "scope_kind": "records", "write_project_ids": [],
                    "source_records": [{"source_key": input_source, "record_key": record}]})
                if status == "exhausted":
                    await c.execute("update business_compute_jobs set attempts=max_attempts where job_id='later-note-input'")
                elif status == "cancel_requested":
                    await c.execute("update business_compute_jobs set cancel_requested_at=clock_timestamp() where job_id='later-note-input'")
                elif status == "expired":
                    await c.execute("update business_compute_jobs set lease_expires_at=clock_timestamp()-interval '1 second' where job_id='later-note-input'")
            async with repo._pool.connection() as c:
                async with c.cursor() as cur:
                    first = await claim_compute_job(cur, worker_id="fixed-arrival-worker")
                assert first["job_id"] == ("later-note-input" if blocks else "older-publisher")
                if blocks:
                    publisher = await (await c.execute("select status,attempts,last_error from business_compute_jobs where job_id='older-publisher'")).fetchone()
                    assert publisher == {"status": "queued", "attempts": 0, "last_error": None}
                    # Admission-only completion fixture, not a calculation mock
                    # claimed to prove actual published business data.
                    await c.execute("update business_compute_jobs set status='succeeded',lease_token=null,lease_expires_at=null where job_id='later-note-input'")
            if blocks:
                async with repo._pool.connection() as c:
                    async with c.cursor() as cur:
                        second = await claim_compute_job(cur, worker_id="next-single-job-run")
                    assert second["job_id"] == "older-publisher"
                    assert second["attempts"] == 1
        finally:
            await repo._pool.close()
    _run_async(run())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("projection,explicit,blocked", [
    ("moved", True, True), ("deleted", True, True),
    ("moved", False, False), ("deleted", False, False),
])
def test_projection_membership_does_not_replace_explicit_scope(postgres_dsn, projection, explicit, blocked):
    async def run():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repo)
            async with repo._pool.connection() as c:
                if projection == "moved":
                    await c.execute("update business_flow_projection_leaf_rows set recognized_project_id='peer' where record_key='published-2'")
                else:
                    await c.execute("delete from business_flow_projection_leaf_rows where record_key='published-2'")
                await _queue_job(c, "older-publisher", ["project-1"], age=10)
                await _queue_job(c, "later-input", ["project-1"] if explicit else [], job_type="rebuild_split_rows", request_scope={
                    "scope_version": 2, "scope_kind": "records", "write_project_ids": ["project-1"] if explicit else [],
                    "source_records": [{"source_key": "ramp", "record_key": "published-2"}]})
            async with repo._pool.connection() as c:
                async with c.cursor() as cur:
                    job = await claim_compute_job(cur, worker_id="boundary")
                assert job["job_id"] == ("later-input" if blocked else "older-publisher")
        finally:
            await repo._pool.close()
    _run_async(run())

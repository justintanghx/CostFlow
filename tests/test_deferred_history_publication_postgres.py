"""A transaction-coalesced financial duplicate is not a failed user operation."""

import asyncio
import selectors
import uuid

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from business_api.app import create_app
from business_api.change_events import PostgresChangeEventStore
from business_api.config import Settings
from business_api.deferred_project_publication import DEFERRED_PUBLICATION_MODE
from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_business_api_runtime_events import _Auth
from tests.test_deferred_project_publication_postgres import _initial_financial

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


@pytest.mark.parametrize("state", ["queued", "running", "cancel_requested", "retained_dead", "bad_link"])
def test_actual_history_batch_coalescence_keeps_readiness_honest(postgres_dsn, monkeypatch, state):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    operation = uuid.uuid4().hex
    user = UserContext(user_id="history-reader", role="super_admin")

    async def seed_batch():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
                operation="upsert", entity_type="project_profile", entity_id="project-1",
                field_key=field, expected_revision=0, client_mutation_id=uuid.uuid4().hex,
                payload={"field_key": field, "new_value": value},
            ) for field, value in (("main_living_area", 100), ("plot_area", 200))])
            result = await repository.commit_mutation_batch(body, user=user, operation_id=operation,
                                                            diagnostics_id="coalesced-financial-read")
            assert len(result["mutations"]) == 2 and result["history"]["undo"][0]["edit_count"] == 2
        finally:
            await repository._pool.close()

    _run_async(seed_batch())
    with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
        jobs = conn.execute("select * from business_compute_jobs where operation_id=%s "
                            "and job_type='recalculate_project_rollups'", (operation,)).fetchall()
        assert len(jobs) == 2
        retained = next(job for job in jobs if job["status"] == "queued")
        duplicate = next(job for job in jobs if job["status"] == "cancelled")
        assert duplicate["cancel_requested_at"] is None
        assert duplicate["request_scope"]["_coalesced_into_job_id"] == retained["job_id"]
        if state == "running":
            # Only seed the reader's live-lease lifecycle state. Business inputs,
            # jobs and the coalescence link above came from the actual batch.
            conn.execute("update business_compute_jobs set status='running',attempts=1,"
                         "lease_token='history-read-lease',lease_owner='history-read-worker',"
                         "lease_expires_at=clock_timestamp()+interval '1 minute' where job_id=%s", (retained["job_id"],))
        elif state == "cancel_requested":
            conn.execute("update business_compute_jobs set cancel_requested_at=clock_timestamp() where job_id=%s",
                         (duplicate["job_id"],))
        elif state == "retained_dead":
            conn.execute("update business_compute_jobs set status='dead' where job_id=%s", (retained["job_id"],))
        elif state == "bad_link":
            foreign = conn.execute("select job_id from business_compute_jobs where operation_id<>%s "
                                   "and job_type='recalculate_project_rollups' and status='succeeded' limit 1",
                                   (operation,)).fetchone()
            assert foreign is not None
            conn.execute("update business_compute_jobs set request_scope=request_scope || %s where job_id=%s",
                         (Jsonb({"_coalesced_into_job_id": foreign["job_id"]}), duplicate["job_id"]))
        expected_count = conn.execute("select count(*) as count from business_compute_jobs").fetchone()["count"]

    class Auth(_Auth):
        async def user_from_bearer(self, _token):
            return user

    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn)
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="http://kong:8000",
        supabase_anon_key="anon"), auth_backend=Auth(), read_model_provider=provider, change_event_store=events)
    app.router.add_event_handler("shutdown", events._pool.close)
    headers = {"Authorization": "Bearer valid", "X-CostFlow-Client-Version": "2.3.2",
               "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"}
    query = {"scope_key": "__org__", "view_key": "cost_summary"}
    try:
        with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(
                selectors.SelectSelector())}) as client:
            for _ in range(2):
                response = client.get("/runtime/snapshots/manifest", params=query, headers=headers)
                assert response.status_code == 503, response.text
                assert response.json()["code"] == (
                    "runtime_snapshot_pending" if state in {"queued", "running"} else "runtime_snapshot_unavailable"
                ), response.text
            with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
                assert conn.execute("select count(*) as count from business_compute_jobs").fetchone()["count"] == expected_count
            if state not in {"queued", "running"}:
                return
            if state == "running":
                with Connection.connect(postgres_dsn) as conn:
                    conn.execute("update business_compute_jobs set status='queued',lease_token=null,lease_owner=null,"
                                 "lease_expires_at=null where job_id=%s", (retained["job_id"],))

            async def finish():
                repository = PostgresBusinessRepository(postgres_dsn)
                try:
                    result = await repository.run_queued_compute_jobs(max_jobs=10)
                    assert result.completed == 1 and not result.failed, result.model_dump()
                finally:
                    await repository._pool.close()

            _run_async(finish())
            ready = client.get("/runtime/snapshots/manifest", params=query, headers=headers)
            assert ready.status_code == 200, ready.text
            with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
                states = conn.execute("select job_id,status from business_compute_jobs where operation_id=%s",
                                      (operation,)).fetchall()
                assert {row["job_id"]: row["status"] for row in states} == {
                    retained["job_id"]: "succeeded", duplicate["job_id"]: "cancelled"}
    finally:
        provider.close()

"""Cold FLOW pages through the actual API, worker, and desktop runtime."""
import asyncio
import selectors
from threading import Event, Thread

import pytest

from business_api.models import SourceImportRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("row_count", [201, 400, 401, 775, 1001, 45945])
def test_cold_flow_pages_keep_one_authoritative_identity(postgres_dsn, tmp_path, row_count, monkeypatch):
    from fastapi.testclient import TestClient

    from business_api.app import create_app
    from business_api.change_events import PostgresChangeEventStore
    from business_api.config import Settings
    from business_api.impact import ImpactGraph
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from tests.test_business_api_runtime_events import _Auth

    async def seed():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            from business_api.compute_projection_jobs import (
                ensure_required_projection_bootstrap_jobs,
            )
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("update cloud_project_master set project_name='16970 Cypress Way' where project_id='project-1'")
                    await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                      "values('local','project-1','yes')")
                    await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                                      "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                                      "('local','01-01-0010','Labor',3)")
                    # Existing empty installation: no source rows, but a verified
                    # zero-row FLOW generation precedes ordinary source imports.
                    await cur.execute("insert into business_flow_projection_outputs(output_revision,detail_rows,rollup_rows,leaf_rows) values(1,0,0,0)")
                    await cur.execute("update business_projection_revisions set revision=1 where projection_key='flow'")
                    await ensure_required_projection_bootstrap_jobs(cur)
            baseline = await repo.run_queued_compute_jobs(max_jobs=20)
            assert all(item.status == "succeeded" for item in baseline.items), baseline
            await repo.import_source(SourceImportRequest(
                source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id="runtime-flow-seed", idempotency_key="runtime-flow-seed",
                rows=[{"record_key": f"speed_lark:request:{index}", "request_no": f"20260906{index:04d}",
                       "amount": "10", "payee": "Vendor", "flow_type": "Reimbursement", "status": "Approved",
                       **({"desc_project": "16970 Cypress Way", "sw_project_addr": "16970 Cypress Way",
                           "flow_type": "Speed Lark", "flow_split_amount": "10",
                           "desc_cost_code": "01-01-0010", "sw_cost_code": "01-01-0010"} if row_count == 775 else {})}
                      for index in range(row_count)]),
                user=UserContext(user_id="seed", role="super_admin"), impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id="runtime-flow-seed", diagnostics_id="runtime-flow-seed")
            result = await repo.run_queued_compute_jobs(max_jobs=20)
            assert result.items and all(item.status == "succeeded" for item in result.items), result
        finally:
            await repo._pool.close()
    _run_async(seed())

    stop, failed = Event(), []
    async def work():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            while not stop.is_set():
                result = await repo.run_queued_compute_jobs(max_jobs=1)
                if any(item.status in {"failed", "dead"} for item in result.items):
                    failed.extend(item.detail for item in result.items if item.status in {"failed", "dead"})
                    return
                await asyncio.sleep(.1)
        except Exception as exc:
            failed.append(type(exc).__name__ + ": " + str(exc))
        finally:
            await repo._pool.close()
    worker = Thread(target=lambda: _run_async(work()), name="runtime-transfer-test-worker")
    worker.start()
    store = PostgresChangeEventStore(postgres_dsn)
    class MetadataProvider(PostgresReadModelProvider):
        def warm_flow_projection(self, **kwargs):
            raise AssertionError("current-contract API must not build a warm FLOW graph")
        def project_master(self):
            raise AssertionError("manifest scope must read project identities only")

    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
                             supabase_url="http://kong:8000", supabase_anon_key="anon"),
                     auth_backend=_Auth(), read_model_provider=MetadataProvider(postgres_dsn), change_event_store=store)
    app.router.add_event_handler("shutdown", store._pool.close)
    runtimes = []
    try:
        with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            adapter = HttpxCloudRuntimeAdapter(
                base_url="http://testserver", token_provider=lambda: "valid",
                session_id_provider=lambda: "session-1", session_registrar=lambda: SessionReady("u1", "session-1", True),
                client=client)
            runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "runtime.sqlite"))
            runtimes.append(runtime)
            scope = CloudScope("u1", "local", "__org__", "flow")
            first = runtime.load_authoritative_snapshot(scope)
            assert not first.manifest.next_cursor
            ids = [row["row_key"] for row in first.payload["rows"]]
            assert len(ids) == len(set(ids)) == row_count
            from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
            headers = {"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "session-1",
                       "X-CostFlow-Client-Version": "2.2.8", "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
            # Older clients retain the existing cursor protocol.
            legacy = client.get("/runtime/snapshots", params={"scope_key": "__org__", "view_key": "flow", "limit": 200}, headers=headers)
            assert legacy.status_code == 200, legacy.text
            legacy_first = legacy.json()
            assert len(legacy_first["payload"]["rows"]) == 200 and legacy_first["next_cursor"]
            legacy_ids = [row["row_key"] for row in legacy_first["payload"]["rows"]]
            next_cursor = legacy_first["next_cursor"]
            while next_cursor and row_count <= 1001:
                continuation = client.get("/runtime/snapshots", params={"scope_key": "__org__", "view_key": "flow", "limit": 200,
                                          "cursor": next_cursor}, headers=headers)
                assert continuation.status_code == 200, continuation.text
                page = continuation.json()
                assert page["revision"] == first.manifest.revision
                legacy_ids.extend(row["row_key"] for row in page["payload"]["rows"])
                next_cursor = page["next_cursor"]
            assert legacy_ids == ids[:len(legacy_ids)]
            if row_count <= 1001:
                assert len(legacy_ids) == row_count
            assert legacy_first["full_content_hash"] == first.manifest.full_content_hash
            for view, cursor in (("flow", "malformed"), ("unknown", ""), ("cost_summary", "stale")):
                rejected = client.get("/runtime/snapshots/manifest",
                    params={"scope_key": "__org__", "view_key": view, "cursor": cursor},
                    headers={"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "session-1",
                             "X-CostFlow-Client-Version": "2.2.8",
                             "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION})
                assert rejected.status_code in {400, 503}, rejected.text
                assert rejected.json()["code"] != "runtime_transfer_pending"
            # Independent desktop cache reads the same published identity.
            other = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "other.sqlite"))
            runtimes.append(other)
            reloaded = other.load_authoritative_snapshot(scope)
            assert reloaded.manifest.content_hash == first.manifest.content_hash
            if row_count == 775:
                from dataclasses import replace

                project = CloudScope("u1", "local", "project-1", "cost_code")
                facts = runtime.load_authoritative_snapshot(replace(project, view_key="project_facts"))
                assert len(facts.payload["leaves"]) == 775
                def no_refetch(*args, **kwargs):
                    raise AssertionError("verified project view preparation must not fetch another fact payload")
                monkeypatch.setattr(adapter, "fetch_snapshot", no_refetch)
                progress = []
                assert runtime.prepare_project_views(project, facts.manifest, cancelled=lambda: False,
                                                     progress=lambda done, total: progress.append((done, total)))
                assert progress[-1] == (5, 5)
                for view in ("cost_code", "supplier", "fee_category", "payment", "cost_summary_detail"):
                    prepared = runtime.load_authoritative_snapshot(replace(project, view_key=view))
                    assert prepared.payload["source_authority"]["content_hash"] == facts.manifest.content_hash
                    if view == "cost_code":
                        assert sum(row["values"].get("row_kind") == "detail" for row in prepared.payload["rows"]) == 775
            assert not failed
    finally:
        for runtime in runtimes:
            runtime.close()
        stop.set()
        worker.join(20)
        assert not worker.is_alive(), "worker did not drain before database teardown"



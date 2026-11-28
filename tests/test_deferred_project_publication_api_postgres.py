"""Demand admission through authenticated HTTP and the released desktop wire."""

import asyncio
import selectors

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.app import create_app
from business_api.authority_jobs import recalculate_contract_rollups
from business_api.change_events import PostgresChangeEventStore
from business_api.config import Settings
from business_api.deferred_project_publication import (
    DEFERRED_PUBLICATION_MODE,
    MATERIALIZE_PROJECT_FACTS_JOB,
)
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.cloud_runtime import (
    CloudScope,
    HttpxCloudRuntimeAdapter,
    SessionReady,
    canonical_snapshot_content_hash,
)
from costflow.services.cloud_view_authority import validate_view_snapshot
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_business_api_runtime_events import _Auth
from tests.test_deferred_project_publication_postgres import _initial_financial
from tests.test_master_edit_history_postgres import _commit
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


@pytest.mark.parametrize("terminal", ["dead", "cancelled"])
def test_terminal_materializer_recovery_uses_real_http_sse_and_toolbar(
        postgres_dsn, monkeypatch, loaded_window, qapp, tmp_path, terminal):
    """A failed cold project can explicitly recover without granting row edits."""
    import business_api.app as api
    import business_api.project_facts_publication as publication
    from business_api.read_models import ReadModelUnavailable
    from costflow.services.cloud_runtime import HttpCloudRuntime, VerifiedSnapshotStore
    from costflow.services.i18n import t
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_runtime import _Protector
    from tests.test_cloud_view_authority import _wait_until

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    user = UserContext(user_id="project-repair-editor", role="editor", project_ids=["project-1"])

    async def seed():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
        finally:
            await repository._pool.close()

    def rows(sql, params=()):
        with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
            return conn.execute(sql, params).fetchall()

    _run_async(seed())
    original_sources = rows("select * from source_transactions order by source_key,record_key")
    original_leaves = rows("select * from business_flow_projection_leaf_rows order by org_id,source_key,record_key,row_id")
    actual_stream = api.sse_event_stream

    async def one_frame(*args, **kwargs):
        stream = actual_stream(*args, **kwargs)
        try:
            yield await anext(stream)
        finally:
            await stream.aclose()

    monkeypatch.setattr(api, "sse_event_stream", one_frame)

    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id="project-repair-admin", role="super_admin") if token == "admin" else user

    class Adapter(HttpxCloudRuntimeAdapter):
        jobs = None
        errors = None

        def start_job(self, command):
            try:
                result = super().start_job(command)
            except Exception as exc:
                self.errors.append((type(exc).__name__, str(exc)))
                raise
            self.jobs.append(result)
            return result

    repository = PostgresBusinessRepository(postgres_dsn)
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn)
    settings = Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="http://kong:8000",
                        supabase_anon_key="anon")
    app = create_app(settings, auth_backend=Auth(), repository=repository,
                     read_model_provider=provider, change_event_store=events)
    app.router.add_event_handler("shutdown", events._pool.close)
    headers = {"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "repair-session",
               "X-CostFlow-Client-Version": "2.3.2", "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"}
    query = {"scope_key": "project-1", "view_key": "cost_code"}
    scope = CloudScope(user.user_id, "local", "project-1", "cost_code")
    window, runtime = loaded_window, None
    try:
        with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            pending = client.get("/runtime/snapshots/manifest", params=query, headers=headers)
            assert pending.status_code == 503 and pending.json()["code"] == "runtime_transfer_pending"
            job_id = rows("select job_id from business_compute_jobs where job_type=%s", (MATERIALIZE_PROJECT_FACTS_JOB,))[0]["job_id"]

            async def drain():
                return await repository.run_queued_compute_jobs(max_jobs=1)

            if terminal == "dead":
                prepare = publication.prepare_project_facts

                async def failing_prepare(*args, **kwargs):
                    raise ReadModelUnavailable("injected cold project preparation failure")

                monkeypatch.setattr(publication, "prepare_project_facts", failing_prepare)
                rows("update business_compute_jobs set max_attempts=1 where job_id=%s returning job_id", (job_id,))
                failed = client.portal.call(drain)
                assert failed.failed == 1 and failed.completed == 0, failed.model_dump()
                monkeypatch.setattr(publication, "prepare_project_facts", prepare)
            else:
                denied = client.post(f"/jobs/{job_id}/cancel", json={}, headers=headers)
                assert denied.status_code == 404  # Demand work is system-owned.
                assert rows("select status from business_compute_jobs where job_id=%s", (job_id,)) == [{"status": "queued"}]
                cancelled = client.post(f"/jobs/{job_id}/cancel", json={},
                                        headers={**headers, "Authorization": "Bearer admin"})
                assert cancelled.status_code == 200, cancelled.text
                client.portal.call(drain)
            assert rows("select status from business_compute_jobs where job_id=%s", (job_id,)) == [{"status": terminal}]
            assert rows("select project_id from business_project_analysis_heads") == []
            original_jobs = rows("select job_id from business_compute_jobs order by job_id")
            for _ in range(2):
                unavailable = client.get("/runtime/snapshots/manifest", params=query, headers=headers)
                assert unavailable.status_code == 503 and unavailable.json()["code"] == "runtime_project_repair_required", unavailable.text
            # FLOW's financial seal remains readable; the production SSE FLOW
            # enricher must not depend on the failed project packet.
            flow = client.get("/runtime/snapshots/manifest", params={**query, "view_key": "flow"}, headers=headers)
            assert flow.status_code == 200, flow.text
            adapter = Adapter(base_url="http://testserver", token_provider=lambda: "valid",
                session_id_provider=lambda: "repair-session",
                session_registrar=lambda: SessionReady(user.user_id, "repair-session", True), client=client)
            adapter.jobs = []
            adapter.errors = []
            runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "repair.sqlite", protector=_Protector()))
            monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_args: None)
            monkeypatch.setattr(window, "_v2_schedule_cloud_read_recovery", lambda *_args: None)
            monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.exec", lambda _box: 0)
            monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.clickedButton", lambda box: box.buttons()[0])
            window._v2_configure_cloud_runtime(runtime, account_id=user.user_id, org_id="local", project_id="project-1",
                authorized_project_ids=("project-1",), scope_factory=CloudScope)
            window._v2_view_mode = ViewMode.COST_CODE
            assert window._v2_request_authoritative_view()
            assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
            assert window._v2_cloud_project_repair_token
            assert t("status.cloud.project_repair_required") in window.lbl_table_hint.text()
            assert window._v2_dyn_grid.grid_model()._business_read_only
            window._v2_cloud_change_scope = scope
            stream = runtime.subscribe_scope_changes(scope, last_event_id=0)
            try:
                event = next(stream)
            finally:
                stream.close()
            assert event.event_type not in {"stream_disconnected", "snapshot_unavailable", "snapshot_pending"}
            window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
            assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
            assert window._v2_cloud_project_repair_token
            assert rows("select job_id from business_compute_jobs order by job_id") == original_jobs
            window._v2_force_recalc()
            assert _wait_until(qapp, lambda: bool(adapter.jobs)), (window.lbl_table_hint.text(), adapter.errors)
            assert len(adapter.jobs) == 1 and adapter.jobs[0].status == "queued"
            assert window._v2_dyn_grid.grid_model()._business_read_only
            repaired_financial = client.portal.call(drain)
            assert repaired_financial.completed == 1 and not repaired_financial.failed, repaired_financial.model_dump()
            # Completion triggers the normal desktop reread, which admits only
            # this project's new target. No test bypasses the pending response.
            assert _wait_until(qapp, lambda: len(rows("select job_id from business_compute_jobs where job_type=%s and status='queued'",
                                                    (MATERIALIZE_PROJECT_FACTS_JOB,))) == 1)
            repaired_packet = client.portal.call(drain)
            assert repaired_packet.completed == 1 and not repaired_packet.failed, repaired_packet.model_dump()
            assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                               and window._v2_cloud_loading_scope is None, timeout=10.0)
            snapshot = window._v2_cloud_snapshot
            assert snapshot.rows and not window._v2_dyn_grid.grid_model()._business_read_only
            assert not window._v2_cloud_publication_error and not window._v2_cloud_project_repair_token
            assert rows("select project_id from business_project_analysis_heads") == [{"project_id": "project-1"}]
            assert rows("select status from business_compute_jobs where job_id=%s", (job_id,)) == [{"status": terminal}]
            assert rows("select * from source_transactions order by source_key,record_key") == original_sources
            assert rows("select * from business_flow_projection_leaf_rows order by org_id,source_key,record_key,row_id") == original_leaves
            other_provider = PostgresReadModelProvider(postgres_dsn)
            other_app = create_app(settings, auth_backend=Auth(), read_model_provider=other_provider, change_event_store=events)
            try:
                with TestClient(other_app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as other_client:
                    other_adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "valid",
                        session_id_provider=lambda: "independent-repair-reader",
                        session_registrar=lambda: SessionReady(user.user_id, "independent-repair-reader", True), client=other_client)
                    other_runtime = HttpCloudRuntime(other_adapter, cache=VerifiedSnapshotStore(tmp_path / "other-repair.sqlite", protector=_Protector()))
                    try:
                        other = other_runtime.load_authoritative_snapshot(scope)
                        assert other.manifest.content_hash == snapshot.content_hash == canonical_snapshot_content_hash(other.payload)
                        assert other.manifest.event_sequence == snapshot.event_sequence
                    finally:
                        other_runtime.close()
            finally:
                other_provider.close()
    finally:
        if runtime is not None:
            runtime.close()
        provider.close()


def test_deferred_http_auth_summary_cold_project_and_cached_packet_cross_financial_revision(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    def rows(sql, params=()):
        with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
            return conn.execute(sql, params).fetchall()

    def counts():
        return rows("select (select count(*) from business_compute_jobs) as jobs,"
                    "(select count(*) from business_project_analysis_heads) as heads,"
                    "(select count(*) from business_project_runtime_snapshots) as packets")[0]

    async def work(*, initial=False, edit=False):
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            if initial:
                async with repository._pool.connection() as conn:
                    await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                       "values('local','project-1','yes')")
                await _initial_financial(repository)
                return None
            if edit:
                return await _commit(repository, UserContext(user_id="editor", role="super_admin"),
                    "project_profile", "project-1", payload={"field_key": "main_living_area", "new_value": 100})
            result = await repository.run_queued_compute_jobs(max_jobs=10)
            assert result.items and all(item.status == "succeeded" for item in result.items), result.model_dump()
            return result
        finally:
            await repository._pool.close()

    _run_async(work(initial=True))

    class Auth(_Auth):
        async def user_from_bearer(self, token):
            return UserContext(user_id="reader" if token == "valid" else "password-required",
                               role="editor", project_ids=["project-1"], force_password_change=token != "valid")

    class Provider(PostgresReadModelProvider):
        full_fact_reads = 0

        def project_runtime_snapshot(self, **kwargs):
            if not kwargs.get("metadata_only", True):
                self.full_fact_reads += 1
            return super().project_runtime_snapshot(**kwargs)

    provider = Provider(postgres_dsn)
    event_store = PostgresChangeEventStore(postgres_dsn)
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
                              supabase_url="http://kong:8000", supabase_anon_key="anon"),
                     auth_backend=Auth(), read_model_provider=provider, change_event_store=event_store)
    app.router.add_event_handler("shutdown", event_store._pool.close)
    # 7bd2a483 / released 2.3.2 uses this v4 presentation header. Request the
    # existing cost_code wire, rather than treating a project_facts packet as a
    # compatible native-view response.
    headers = {"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "session-1",
               "X-CostFlow-Client-Version": "2.3.2", "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"}
    project_query = {"scope_key": "project-1", "view_key": "cost_code"}
    try:
        with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            baseline = counts()
            assert baseline["heads"] == baseline["packets"] == 0
            missing_auth = client.get("/runtime/snapshots/manifest", params=project_query,
                                      headers={key: value for key, value in headers.items() if key != "Authorization"})
            assert missing_auth.status_code == 401 and missing_auth.json()["code"] == "missing_bearer_token"
            denied = client.get("/runtime/snapshots/manifest", params=project_query,
                                headers={**headers, "Authorization": "Bearer password-required"})
            assert denied.status_code == 403 and denied.json()["code"] == "password_change_required"
            assert counts() == baseline, "Rejected readers cannot create durable cache work"

            summary = client.get("/runtime/snapshots", params={"scope_key": "__org__", "view_key": "cost_summary"}, headers=headers)
            assert summary.status_code == 200, summary.text
            summary_wire = summary.json()
            assert summary_wire["state"] == "ready"
            assert canonical_snapshot_content_hash(summary_wire["payload"]) == summary_wire["content_hash"]
            assert counts() == baseline, "The global financial view must not prepare even one fact packet"

            for _ in range(2):
                pending = client.get("/runtime/snapshots/manifest", params=project_query, headers=headers)
                assert pending.status_code == 503 and pending.json()["code"] == "runtime_transfer_pending", pending.text
            assert counts() == {**baseline, "jobs": baseline["jobs"] + 1}
            result = _run_async(work())
            assert len(result.items) == 1 and result.items[0].job_type == MATERIALIZE_PROJECT_FACTS_JOB
            assert rows("select project_id from business_project_analysis_heads") == [{"project_id": "project-1"}]

            adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "valid",
                session_id_provider=lambda: "session-1", session_registrar=lambda: SessionReady("reader", "session-1", True), client=client)
            scope = CloudScope("reader", "local", "project-1", "cost_code")
            manifest = adapter.fetch_snapshot_manifest(scope)
            first = adapter.fetch_snapshot(manifest)
            verified = validate_view_snapshot(first, expected_scope=scope)
            assert verified.state == "ready" and verified.rows
            assert canonical_snapshot_content_hash(first.payload) == manifest.content_hash == first.manifest.content_hash
            assert first.payload["view_key"] == "cost_code"
            after_first = provider.full_fact_reads
            same_manifest = adapter.fetch_snapshot_manifest(scope)
            second = adapter.fetch_snapshot(same_manifest)
            assert second == first and provider.full_fact_reads == after_first, "A warm native view reuses its exact packet-derived cache"

            changed = _run_async(work(edit=True))
            assert changed.queued_jobs
            while_financial_pending = client.get("/runtime/snapshots", params=project_query, headers=headers)
            assert while_financial_pending.status_code == 503
            assert while_financial_pending.json()["code"] == "runtime_snapshot_pending"
            # This rejects a cached old packet before any financial worker runs.
            assert provider.full_fact_reads == after_first
            _run_async(work())
            assert rows("select content_hash from business_project_runtime_snapshots where view_key='project_facts'")
            before_readmission = counts()
            new_target = client.get("/runtime/snapshots/manifest", params=project_query, headers=headers)
            assert new_target.status_code == 503 and new_target.json()["code"] == "runtime_transfer_pending", new_target.text
            assert counts() == {**before_readmission, "jobs": before_readmission["jobs"] + 1}
            _run_async(work())
            current_manifest = adapter.fetch_snapshot_manifest(scope)
            current = adapter.fetch_snapshot(current_manifest)
            assert current_manifest.content_hash != manifest.content_hash
            assert int(current.manifest.revision) > int(first.manifest.revision)
            assert canonical_snapshot_content_hash(current.payload) == current_manifest.content_hash
            assert validate_view_snapshot(current, expected_scope=scope).state == "ready"
            assert rows("select project_id from business_project_analysis_heads") == [{"project_id": "project-1"}]
    finally:
        provider.close()


@pytest.mark.parametrize("terminal", ["dead", "cancelled", "exhausted", "expired_exhausted"])
def test_deferred_http_terminal_precursor_is_unavailable_without_admitting_facts(postgres_dsn, monkeypatch, terminal):
    """A real queue dependency that cannot finish is not an endless read retry."""
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def seed():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                await _queue_job(conn, "source-input", ["project-1"], job_type="fingerprint_source_rows")
                await _queue_job(conn, "source-financial", ["project-1"],
                                 request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
                # Deliberately seed lifecycle states under one operation; no
                # business input is changed or claimed to have been imported.
                await conn.execute("update business_compute_jobs set operation_id='source-input' "
                                   "where job_id='source-financial'")
        finally:
            await repository._pool.close()

    _run_async(seed())
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn)
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
        supabase_url="http://kong:8000", supabase_anon_key="anon"),
        auth_backend=_Auth(), read_model_provider=provider, change_event_store=events)
    app.router.add_event_handler("shutdown", events._pool.close)
    headers = {"Authorization": "Bearer valid", "X-CostFlow-Client-Version": "2.3.2",
               "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"}
    queries = ({"scope_key": "__org__", "view_key": "cost_summary"},
               {"scope_key": "project-1", "view_key": "cost_code"})
    try:
        with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            for query in queries:
                pending = client.get("/runtime/snapshots/manifest", params=query, headers=headers)
                assert pending.status_code == 503 and pending.json()["code"] == "runtime_snapshot_pending", pending.text
            with Connection.connect(postgres_dsn) as conn:
                conn.execute("update business_compute_jobs set status=%s,attempts=case when %s "
                             "then max_attempts else attempts end,lease_expires_at=case when %s then now()-interval '1 minute' "
                             "else lease_expires_at end where job_id='source-input'",
                             ("running" if terminal == "expired_exhausted" else "failed" if terminal == "exhausted" else terminal,
                              terminal in {"exhausted", "expired_exhausted"}, terminal == "expired_exhausted"))
            for _ in range(2):
                for query in queries:
                    failed = client.get("/runtime/snapshots/manifest", params=query, headers=headers)
                    assert failed.status_code == 503 and failed.json()["code"] == "runtime_snapshot_unavailable", failed.text
            with Connection.connect(postgres_dsn) as conn:
                assert conn.execute("select count(*) from business_compute_jobs where job_type=%s",
                                    (MATERIALIZE_PROJECT_FACTS_JOB,)).fetchone()[0] == 0
                assert conn.execute("select count(*) from business_project_analysis_heads").fetchone()[0] == 0
                # Old failed inputs do not poison a completed financial
                # generation: only dependencies of active financial work block.
                conn.execute("update business_compute_jobs set status='succeeded' where job_id='source-financial'")
            summary = client.get("/runtime/snapshots/manifest", params=queries[0], headers=headers)
            assert summary.status_code == 200, summary.text
    finally:
        provider.close()


@pytest.mark.parametrize("view_key", ["flow", "cost_code"])
def test_real_source_code_edit_and_enriched_own_job_event_keep_next_record_editable(
        postgres_dsn, monkeypatch, loaded_window, qapp, tmp_path, view_key, record_property):
    """Actual Grid input, HTTP commit, PG source jobs and server-enriched SSE."""
    import copy
    import time
    import uuid

    from PyQt6.QtCore import Qt

    import business_api.app as api
    from business_api.impact import ImpactGraph
    from business_api.models import SourceImportRequest
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        MutationCommand,
        VerifiedSnapshotStore,
    )
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_runtime import _Protector
    from tests.test_cloud_view_authority import _wait_until

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    user = UserContext(user_id="source-sse-editor", role="super_admin")

    async def seed():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                await conn.execute("update cloud_project_master set project_name='16970 Cypress Way',revision=revision+1 "
                                   "where project_id='project-1'")
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                    "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                    "('local','01-01-0010','Original',3),('local','01-01-0020','Changed',3)")
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','project-1','yes')")
                # A real empty baseline keeps the output and revision counter aligned.
                async with conn.cursor() as cur:
                    baseline = await recalculate_contract_rollups(cur, {"job_id": "sse-contracts"})
                    assert baseline.output_revision == 1 and baseline.row_count == 0
            source = [{"record_key": f"speed_lark:request:sse-{index}", "request_no": f"20260909{index:04}",
                       "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                       "flow_type": "Speed Lark", "desc_project": "16970 Cypress Way", "desc_cost_code": "01-01-0010",
                       "sw_project_addr": "16970 Cypress Way", "sw_cost_code": "01-01-0010"} for index in (1, 2)]
            body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                                       client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=source)
            await repo.import_source(body, user=user, impact=ImpactGraph().resolve("import", "source_rows"),
                                     operation_id=body.client_import_id, diagnostics_id="real-sse-seed")
            completed = await repo.run_queued_compute_jobs(max_jobs=10)
            assert completed.completed == 5 and not completed.failed, completed.model_dump()
            async with repo._pool.connection() as conn:
                return [dict(row) for row in await (await conn.execute(
                    "select * from source_transactions order by source_key,record_key")).fetchall()]
        finally:
            await repo._pool.close()

    original_sources = _run_async(seed())
    # Bound only transport lifetime. The actual /events route, PostgreSQL store,
    # serializer and production FLOW enricher still construct every frame.
    actual_stream = api.sse_event_stream

    async def one_frame(*args, **kwargs):
        stream = actual_stream(*args, **kwargs)
        try:
            yield await anext(stream)
        finally:
            await stream.aclose()

    monkeypatch.setattr(api, "sse_event_stream", one_frame)

    class Auth(_Auth):
        async def user_from_bearer(self, _token):
            return user

    repository = PostgresBusinessRepository(postgres_dsn)
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn)
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="http://kong:8000",
        supabase_anon_key="anon"), auth_backend=Auth(), repository=repository,
        read_model_provider=provider, change_event_store=events)
    app.router.add_event_handler("shutdown", events._pool.close)
    window = loaded_window
    runtime = None
    stream_errors = []

    class ObservedAdapter(HttpxCloudRuntimeAdapter):
        def stream_scope_changes(self, *args, **kwargs):
            try:
                yield from super().stream_scope_changes(*args, **kwargs)
            except Exception as error:
                stream_errors.append(str(error))
                raise

    try:
        with TestClient(app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}) as client:
            adapter = ObservedAdapter(base_url="http://testserver", token_provider=lambda: "valid",
                session_id_provider=lambda: "source-sse-session",
                session_registrar=lambda: SessionReady(user.user_id, "source-sse-session", True), client=client)
            if view_key == "cost_code":
                pending = client.get("/runtime/snapshots/manifest", params={"scope_key": "project-1", "view_key": view_key},
                    headers={"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "source-sse-session",
                             "X-CostFlow-Client-Version": "2.3.2",
                             "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"})
                assert pending.status_code == 503 and pending.json()["code"] == "runtime_transfer_pending", pending.text

                async def prepare_requested_project():
                    return await repository.run_queued_compute_jobs(max_jobs=1)

                prepared = client.portal.call(prepare_requested_project)
                assert prepared.completed == 1 and not prepared.failed, prepared.model_dump()
            runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "actual-sse.sqlite", protector=_Protector()))
            monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_args: None)
            monkeypatch.setattr(window, "_v2_schedule_cloud_read_recovery", lambda *_args: None)
            window._v2_flow_group_by_cost_code = False
            window._v2_configure_cloud_runtime(runtime, account_id=user.user_id, org_id="local", project_id="project-1",
                authorized_project_ids=("project-1",), scope_factory=CloudScope, mutation_factory=MutationCommand)
            window._v2_view_mode = ViewMode(view_key)
            assert window._v2_request_authoritative_view()
            assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
            model = window._v2_dyn_grid.grid_model()
            editable = [row.row_id for row in model.rows() if "recognized_cost_code" in (row.editable_override or ())]
            assert len(editable) == 2
            column = next(i for i, item in enumerate(model.columns()) if item.key == "recognized_cost_code")

            def cell(row_id):
                return model.index(model.row_for_id(row_id), column)

            def waiting():
                return (window._v2_cloud_active_mutation is None and window._v2_cloud_loading_scope is None
                        and bool(window._v2_cloud_page_unavailable_reason))

            original = window._v2_cloud_snapshot
            original_payload = copy.deepcopy(original.payload)
            scope = CloudScope(user.user_id, "local", "project-1", view_key)
            edit_started = time.perf_counter()
            assert model.setData(cell(editable[0]), "01-01-0020")
            record_property("first_grid_input_return_seconds", time.perf_counter() - edit_started)
            assert _wait_until(qapp, waiting), window._v2_cloud_last_mutation_error
            assert window._v2_cloud_leaf_edit_acks, window._v2_cloud_last_mutation_error
            assert model.flags(cell(editable[1])) & Qt.ItemFlag.ItemIsEditable
            record_property("first_edit_to_next_record_editable_seconds", time.perf_counter() - edit_started)
            cursor = original.event_sequence
            window._v2_cloud_change_scope = scope
            own = None
            observed = []
            for _ in range(8):
                stream = runtime.subscribe_scope_changes(scope, last_event_id=cursor)
                try:
                    event = next(stream)
                finally:
                    stream.close()
                assert event.sequence > cursor, (event.event_type, event.sequence, cursor, stream_errors)
                cursor = event.sequence
                observed.append({"event": (event.entity_type, event.entity_id, event.field_key, event.sequence, event.revision),
                    "actor_matches": event.actor_id == user.user_id, "operation_present": bool(event.operation_id),
                    "event_client_id": event.client_mutation_id,
                    "acks": [{"identity": ack["identity"], "sequence": ack["event_sequence"], "revision": ack["revision"],
                              "ack_client_id": ack.get("client_mutation_id"),
                              "client_matches": ack.get("client_mutation_id") == event.client_mutation_id,
                              "hash_matches": ack.get("content_hash") == event.content_hash}
                             for ack in window._v2_cloud_leaf_edit_acks.values()]})
                window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
                if event.entity_type == "edit_history":
                    assert window._v2_cloud_leaf_edit_acks, "History retains proof without attesting the operation"
                    assert not model.flags(cell(editable[1])) & Qt.ItemFlag.ItemIsEditable
                if event.entity_type == "split_row":
                    own = event
                    break
            assert own is not None and own.client_mutation_id and own.operation_id
            if view_key == "flow":
                assert own.publication_pending_code == "runtime_snapshot_pending"
            assert "_snapshot_manifest" not in own.payload, "The production enricher cannot attach stale financial metadata"
            assert _wait_until(qapp, waiting)
            assert _wait_until(qapp, lambda: bool(model.flags(cell(editable[1])) & Qt.ItemFlag.ItemIsEditable)), observed
            async def first_job():
                return await repository.run_queued_compute_jobs(max_jobs=1)
            finished = client.portal.call(first_job)
            assert finished.completed == 1 and not finished.failed, finished.model_dump()
            job = None
            for _ in range(8):
                stream = runtime.subscribe_scope_changes(scope, last_event_id=cursor)
                try:
                    event = next(stream)
                finally:
                    stream.close()
                assert event.sequence > cursor, (event.event_type, event.sequence, cursor)
                cursor = event.sequence
                window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
                if event.entity_type == "compute_job":
                    job = event
                    break
            assert job is not None and job.operation_id == own.operation_id
            if view_key == "flow":
                assert job.publication_pending_code == "runtime_snapshot_pending"
            assert not job.client_mutation_id
            assert "_snapshot_manifest" not in job.payload
            assert _wait_until(qapp, waiting)
            assert window._v2_cloud_snapshot is original and original.payload == original_payload
            assert model.setData(cell(editable[1]), "01-01-0020"), "An own early job must not fence the independent record"
            assert _wait_until(qapp, waiting)
            assert len(window._v2_cloud_leaf_edit_acks) == 2
            acknowledgments = {ack["identity"][1]: ack["revision"] for ack in window._v2_cloud_leaf_edit_acks.values()}

            async def finish_jobs():
                result = await repository.run_queued_compute_jobs(max_jobs=20)
                assert result.items and not result.failed, result.model_dump()
                async with repository._pool.connection() as conn:
                    remaining = await (await conn.execute("select count(*) as count from business_compute_jobs "
                        "where status not in ('succeeded','cancelled')")).fetchone()
                    source_rows = await (await conn.execute(
                        "select * from source_transactions order by source_key,record_key")).fetchall()
                assert remaining["count"] == 0
                assert [dict(row) for row in source_rows] == original_sources

            client.portal.call(finish_jobs)
            assert window._v2_request_authoritative_view(preserve_verified_surface=True)
            if view_key == "cost_code":
                def packet_admitted():
                    with Connection.connect(postgres_dsn) as conn:
                        return conn.execute("select count(*) from business_compute_jobs where job_type=%s and status='queued'",
                                            (MATERIALIZE_PROJECT_FACTS_JOB,)).fetchone()[0] == 1

                assert _wait_until(qapp, packet_admitted)
                assert window._v2_cloud_snapshot is original, "A missing demanded packet must not activate an old generation"
                prepared = client.portal.call(prepare_requested_project)
                assert prepared.completed == 1 and not prepared.failed, prepared.model_dump()
            assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
                               and window._v2_cloud_snapshot is not original)
            current = window._v2_cloud_snapshot
            assert not window._v2_cloud_leaf_edit_acks and not window._v2_cloud_last_mutation_error
            assert current.event_sequence > original.event_sequence and current.content_hash != original.content_hash
            assert original.payload == original_payload
            current_rows = [row for row in model.rows() if "recognized_cost_code" in (row.editable_override or ())]
            assert len(current_rows) == 2
            if view_key == "flow":
                assert {row.row_id for row in current_rows} == set(editable)
            current_entities = set()
            for row in current_rows:
                assert row.raw_cells["recognized_cost_code"] == row.cells["recognized_cost_code"] == "01-01-0020 Changed"
                assert row.semantic_edit_values["recognized_cost_code"] == "01-01-0020"
                metadata = window._v2_cloud_row_metadata[row.row_id]
                descriptor = metadata["field_mutations"]["recognized_cost_code"]
                current_entities.add(descriptor["entity_id"])
                assert int(descriptor["expected_revision"]) == acknowledgments[descriptor["entity_id"]]
            assert current_entities == set(acknowledgments), "Regrouping must retain the exact edited physical leaves"

            independent_provider = PostgresReadModelProvider(postgres_dsn)
            independent_events = PostgresChangeEventStore(postgres_dsn)
            independent_app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
                supabase_url="http://kong:8000", supabase_anon_key="anon"), auth_backend=Auth(),
                read_model_provider=independent_provider, change_event_store=independent_events)
            independent_app.router.add_event_handler("shutdown", independent_events._pool.close)
            try:
                with TestClient(independent_app, backend_options={"loop_factory": lambda: asyncio.SelectorEventLoop(
                        selectors.SelectSelector())}) as independent_client:
                    independent_adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "valid",
                        session_id_provider=lambda: "independent-session",
                        session_registrar=lambda: SessionReady(user.user_id, "independent-session", True), client=independent_client)
                    manifest = independent_adapter.fetch_snapshot_manifest(scope)
                    envelope = independent_adapter.fetch_snapshot(manifest)
                    assert validate_view_snapshot(envelope, expected_scope=scope).state == "ready"
                    assert canonical_snapshot_content_hash(envelope.payload) == manifest.content_hash
                    assert manifest.event_sequence == current.event_sequence
                    if view_key == "flow":
                        assert manifest.content_hash == current.content_hash
                    else:
                        # The desktop assembles COST_CODE from project_facts;
                        # compare independent clients at that same wire contract.
                        other_runtime = HttpCloudRuntime(independent_adapter,
                            cache=VerifiedSnapshotStore(tmp_path / "other-cost-code.sqlite", protector=_Protector()))
                        try:
                            other = other_runtime.load_authoritative_snapshot(scope)
                            assert other.manifest.content_hash == current.content_hash == canonical_snapshot_content_hash(other.payload)
                            assert other.manifest.event_sequence == current.event_sequence
                        finally:
                            other_runtime.close()
                    record_property("fixture", "two real source records; in-process HTTP; local PostgreSQL; manually drained jobs and SSE")
            finally:
                independent_provider.close()
    finally:
        if runtime is not None:
            runtime.close()
        provider.close()

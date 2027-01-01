"""Two real desktop windows over loopback HTTP/SSE and production PostgreSQL OCC."""

import asyncio
import copy
import multiprocessing
import os
import selectors
import socket
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from business_api.app import create_app
from business_api.change_events import PostgresChangeEventStore
from business_api.config import Settings
from business_api.deferred_project_publication import DEFERRED_PUBLICATION_MODE
from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.business_api_client import BusinessApiClient
from costflow.services.cloud_runtime import (
    CloudRuntimeError,
    CloudScope,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    MutationCommand,
    SessionReady,
    VerifiedSnapshotStore,
    canonical_snapshot_content_hash,
)
from costflow.views.grid_columns import ViewMode
from tests.conftest import loaded_window as _loaded_window
from tests.conftest import main_window as _main_window
from tests.test_business_api_contracts import FakeSessionChecker
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_cloud_runtime import _Protector
from tests.test_cloud_view_authority import _wait_until

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


def _cold_desktop_readback(connection, base_url, root, supplier_row_id, contract_id, recovery_database=None,
                           project_expectations=None):
    """Start a separate source GUI process with no shared window or cache."""
    from tests.conftest import _silence_dialogs

    root = Path(root)
    root.mkdir()
    app = QApplication([])
    patch = pytest.MonkeyPatch()
    _silence_dialogs.__wrapped__(patch, SimpleNamespace(node=SimpleNamespace(get_closest_marker=lambda _name: None)))
    fixture = _main_window.__wrapped__(app, root, patch)
    window = next(fixture)
    runtime = None
    try:
        account = "desktop-a" if recovery_database else "desktop-b"
        session = f"cold-session-{account}"
        if recovery_database:
            import shutil

            shutil.copy2(recovery_database, window._v2_undo_stack.store.path)
        api = BusinessApiClient(base_url=base_url, token_provider=lambda: account,
            actor_session_id_provider=lambda: session, version_provider=lambda: "2.4.8",
            diagnostics_enabled=False)
        patch.setattr("costflow.services.business_api_read_models.build_business_api_client_from_cloud", lambda *_: api)
        window.session = SimpleNamespace(user_id=account)
        window._costflow_cloud = SimpleNamespace(is_configured=True, is_logged_in=True,
            session_id=lambda: session)
        adapter = HttpxCloudRuntimeAdapter(base_url=base_url, token_provider=lambda: account,
            session_id_provider=lambda: session,
            session_registrar=lambda: SessionReady(account, session, True),
            client=httpx.Client(trust_env=False))
        runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(root / "cache.sqlite", protector=_Protector()))
        window._v2_configure_cloud_runtime(runtime, account_id=account, org_id="local", project_id="project-1",
            authorized_project_ids=("project-1", "project-2"), scope_factory=CloudScope, mutation_factory=MutationCommand)
        if project_expectations:
            from tests.project_fields_acceptance import assert_project_values

            window._v2_view_mode = ViewMode.PROJECT_INFO
            assert window._v2_request_authoritative_view()
            for mode in (ViewMode.PROJECT_INFO, ViewMode.COST_SUMMARY):
                if mode == ViewMode.COST_SUMMARY:
                    window._v2_on_view_mode_changed(mode)
                assert _wait_until(app, lambda mode=mode: window._v2_cloud_snapshot is not None
                    and window._v2_cloud_snapshot.scope.view_key == mode.value
                    and window._v2_cloud_loading_scope is None, timeout=30)
                values = next(row["values"] for row in window._v2_cloud_snapshot.payload["rows"]
                              if row["row_key"] == "project-1")
                assert_project_values(values, project_expectations[mode.value])
            connection.send({"status": "passed", "pid": os.getpid(), "views": list(project_expectations)})
            return
        if recovery_database:
            history = window._v2_undo_stack
            history.refresh()
            assert _wait_until(app, lambda: history.identity is not None and history.worker is None
                and history.pending is None, timeout=15)
            assert history.store.read_all(("local", account)) == ()
            connection.send({"status": "passed", "pid": os.getpid(), "recovery": "read-confirmed-after-cold-start"})
            return
        window._v2_view_mode = ViewMode.COST_CODE
        window._v2_flow_group_by_cost_code = False
        window.show()
        assert window._v2_request_authoritative_view()
        assert _wait_until(app, lambda: window._v2_cloud_snapshot is not None
            and window._v2_cloud_loading_scope is None, timeout=20)
        pending = window._v2_cloud_row_payload("scope:01-01-0000")["subject_unincurred_dynamic_cost"]
        assert float(str(pending).replace(",", "")) == 125
        assert window._v2_cloud_row_payload(supplier_row_id)["recognized_vendor_name"] == "Alternate supplier"
        window._v2_on_view_mode_changed(ViewMode.CONTRACT_LEDGER)
        assert _wait_until(app, lambda: window._v2_cloud_snapshot is not None
            and window._v2_cloud_snapshot.scope.view_key == "contract_ledger"
            and window._v2_cloud_loading_scope is None, timeout=20)
        assert window._v2_dyn_grid.grid_model().row_for_id(contract_id) is None
        connection.send({"status": "passed", "pid": os.getpid(), "pending": 125,
                         "supplier": "Alternate supplier", "contract_deleted": True})
    except BaseException as error:
        connection.send({"status": "failed", "type": type(error).__name__, "message": str(error)})
        raise
    finally:
        window._v2_cancel_cloud_change_listener()
        if runtime is not None:
            runtime.close()
        fixture.close()
        patch.undo()
        connection.close()


@pytest.mark.parametrize("acceptance_lane", ["flow", "project_fields"])
def test_two_desktops_edit_code_and_amount_without_waiting_for_other_project(
        postgres_dsn, monkeypatch, loaded_window, qapp, tmp_path, sample_source_bundle, record_property, acceptance_lane):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    users = {key: UserContext(user_id=key, role="super_admin") for key in ("desktop-a", "desktop-b")}

    class Auth:
        async def user_from_bearer(self, token):
            return users[token]

    repository = PostgresBusinessRepository(postgres_dsn)
    provider = PostgresReadModelProvider(postgres_dsn)
    events = PostgresChangeEventStore(postgres_dsn)
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
        supabase_url="http://unused-auth", supabase_anon_key="synthetic"), auth_backend=Auth(),
        session_checker=FakeSessionChecker(), repository=repository,
        read_model_provider=provider, change_event_store=events)
    # Preserve the production handlers. Record only exception types and source
    # locations so CI can distinguish pending reads from a failed projection.
    from fastapi import HTTPException

    read_failures = []

    def observed_handler(original):
        async def handler(request, exc):
            status = getattr(exc, "status_code", 500)
            if status >= 500:
                chain = []
                cause = exc
                while cause is not None and len(chain) < 5:
                    frames = traceback.extract_tb(cause.__traceback__)
                    origin = (frames[-1].name, frames[-1].lineno) if frames else None
                    chain.append((type(cause).__name__, origin))
                    cause = cause.__cause__
                if not read_failures or read_failures[-1] != chain:
                    read_failures.append(chain)
            return await original(request, exc)
        return handler

    for kind in (HTTPException, Exception):
        app.exception_handlers[kind] = observed_handler(app.exception_handlers[kind])

    mutation_requests = []
    mutation_starts = []
    mutation_transport = []

    def trace_mutation_request(request):
        if request.method == "POST" and request.url.path in {"/mutations", "/mutations/batch"}:
            key = request.headers.get("Idempotency-Key")

            def trace(event, info):
                error = info.get("exception")
                mutation_transport.append((key, event, type(error).__name__ if error else None))

            request.extensions["trace"] = trace

    def trace_mutation_response(response):
        request = response.request
        if request.method == "POST" and request.url.path in {"/mutations", "/mutations/batch"}:
            mutation_transport.append((request.headers.get("Idempotency-Key"), "response",
                                       response.status_code, response.headers.get("connection")))

    @app.middleware("http")
    async def observe_mutation(request, call_next):
        observed = request.method == "POST" and request.url.path in {"/mutations", "/mutations/batch"}
        if observed:
            mutation_starts.append((request.headers.get("Idempotency-Key"), request.url.path))
        try:
            response = await call_next(request)
        except Exception:
            if observed:
                mutation_requests.append((request.headers.get("Idempotency-Key"), 500))
            raise
        if observed:
            mutation_requests.append((request.headers.get("Idempotency-Key"), response.status_code))
        return response
    loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    base_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False,
        timeout_graceful_shutdown=5))
    errors = []

    def serve():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(server.serve(sockets=[sock]))
        except Exception as error:
            errors.append(type(error).__name__)
        finally:
            loop.run_until_complete(events._pool.close())
            loop.run_until_complete(repository._pool.close())
            loop.close()

    thread = threading.Thread(target=serve, name="costflow-client-acceptance-http", daemon=True)
    thread.start()

    def run(coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout=30)

    async def seed():
        async with repository._pool.connection() as conn:
            await conn.execute("update cloud_project_master set project_name='16970 Cypress Way',revision=revision+1 "
                               "where project_id='project-1'")
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "values('local','project-1','yes'),('local','project-2','yes')")
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                               "values('local','project-2','1049 Willow Road')")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                "('local','01-01-0010','Original',3),('local','01-01-0020','Changed',3)")
            await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values "
                "('local','vendor-a','Acme'),('local','vendor-b','Alternate supplier')")
            if acceptance_lane == "project_fields":
                from business_api.models import MutationDryRunRequest
                from business_api.postgres_mutations import apply_typed_mutation

                async with conn.cursor() as cur:
                    for view in ("project_info", "cost_summary"):
                        await apply_typed_mutation(cur, MutationDryRunRequest(operation="upsert",
                            entity_type="custom_column", entity_id=f"{view}:custom_release249_text",
                            client_mutation_id=uuid.uuid4().hex,
                            payload={"view_key": view, "column_key": "custom_release249_text",
                                     "label": "Synthetic custom note", "value_type": "text"}), users["desktop-a"])
            await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                               "values(1,'desktop-contracts','recalculate_contract_rollups',0)")
            await conn.execute("insert into business_projection_revisions(projection_key,revision) "
                               "values('contract_rollup',1) on conflict(projection_key) "
                               "do update set revision=excluded.revision")
        source = [{"record_key": f"speed_lark:request:desktop-{p}-{i}", "request_no": f"20260909{p}{i:03}",
                   "amount": "100", "flow_split_amount": "100", "payee": "Acme", "status": "Approved",
                   "flow_type": "Speed Lark", "desc_project": name, "desc_cost_code": "01-01-0010",
                   "sw_project_addr": name, "sw_cost_code": "01-01-0010"}
                  for p, name in ((1, "16970 Cypress Way"), (2, "1049 Willow Road")) for i in (1, 2)]
        body = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                                   client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=source)
        await repository.import_source(body, user=users["desktop-a"],
            impact=ImpactGraph().resolve("import", "source_rows"), operation_id=body.client_import_id,
            diagnostics_id="two-desktop-seed")
        result = await repository.run_queued_compute_jobs(max_jobs=10)
        assert result.completed == 5 and not result.failed, result.model_dump()
        async with repository._pool.connection() as conn:
            return [dict(row) for row in await (await conn.execute(
                "select * from source_transactions order by source_key,record_key")).fetchall()]

    runtimes = []
    windows = [loaded_window]
    peer_fixture = None
    worker_stop = threading.Event()
    worker_future = None
    beats = []
    first_signal_received = threading.Event()
    release_first_ack = threading.Event()
    first_ack_held = threading.Event()
    heartbeat = QTimer()
    heartbeat.setInterval(10)
    heartbeat.timeout.connect(lambda: beats.append(time.perf_counter()))
    try:
        assert _wait_until(qapp, lambda: server.started or errors, timeout=10) and not errors, errors
        original_sources = run(seed())
        with monkeypatch.context() as peer_patch:
            peer_path = tmp_path / "peer"
            peer_path.mkdir()
            peer_fixture = _main_window.__wrapped__(qapp, peer_path, peer_patch)
            windows.append(_loaded_window.__wrapped__(next(peer_fixture), sample_source_bundle))
            for number, (account, window) in enumerate(zip(users, windows, strict=True), start=1):
                def permission_transport(method, url, headers, body):
                    response = httpx.request(method, url, headers=headers, content=body, trust_env=False)
                    return response.status_code, response.text
                permission_client = BusinessApiClient(base_url=base_url,
                    token_provider=lambda account=account: account,
                    actor_session_id_provider=lambda account=account: f"session-{account}",
                    version_provider=lambda: "2.4.7", transport=permission_transport,
                    diagnostics_enabled=False)
                window.session = SimpleNamespace(user_id=account, role="super_admin")
                window._costflow_cloud = SimpleNamespace(is_configured=True, is_logged_in=True,
                    session_id=lambda account=account: f"session-{account}",
                    test_permission_client=permission_client)
                peer_patch.setattr("costflow.services.business_api_read_models.build_business_api_client_from_cloud",
                    lambda db, cloud: cloud.test_permission_client)
                adapter = HttpxCloudRuntimeAdapter(base_url=base_url,
                    token_provider=lambda account=account: account,
                    session_id_provider=lambda account=account: f"session-{account}",
                    session_registrar=lambda account=account: SessionReady(account, f"session-{account}", True),
                    client=httpx.Client(trust_env=False, event_hooks={
                        "request": [trace_mutation_request], "response": [trace_mutation_response]}))
                runtime = HttpCloudRuntime(adapter,
                    cache=VerifiedSnapshotStore(tmp_path / f"cache-{account}.sqlite", protector=_Protector()))
                runtimes.append(runtime)
                if number == 1:
                    submit = adapter.submit_mutation
                    def hold_first_ack(command, *, submit=submit, **kwargs):
                        result = submit(command, **kwargs)
                        if not first_ack_held.is_set():
                            first_ack_held.set()
                            assert release_first_ack.wait(40), "first ACK was not released after cold recovery check"
                        return result
                    monkeypatch.setattr(adapter, "submit_mutation", hold_first_ack)
                    scope_changed = window._v2_on_cloud_scope_changed
                    def observe_first_signal(generation, scope, event, *, scope_changed=scope_changed):
                        scope_changed(generation, scope, event)
                        active = windows[0]._v2_cloud_active_mutation or {}
                        if (active.get("context") or {}).get("leaf_edit_observed_event") is event:
                            first_signal_received.set()
                    monkeypatch.setattr(window, "_v2_on_cloud_scope_changed", observe_first_signal)
                # Admit the two demanded packets through the real HTTP route.
                response = httpx.get(base_url + "/runtime/snapshots/manifest", trust_env=False,
                    params={"scope_key": f"project-{number}", "view_key": "cost_code"}, headers={
                        "Authorization": f"Bearer {account}", "X-CostFlow-Actor-Session-Id": f"session-{account}",
                        "X-CostFlow-Client-Version": "2.3.2",
                        "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4"})
                assert response.status_code == 503 and response.json()["code"] == "runtime_transfer_pending", response.text
                result = run(repository.run_queued_compute_jobs(max_jobs=1))
                assert result.completed == 1 and not result.failed, result.model_dump()
                window._v2_flow_group_by_cost_code = False
                window._v2_configure_cloud_runtime(runtime, account_id=account, org_id="local",
                    project_id=f"project-{number}", authorized_project_ids=("project-1", "project-2"),
                    scope_factory=CloudScope, mutation_factory=MutationCommand)
                window._v2_view_mode = ViewMode.COST_CODE
                assert window._v2_request_authoritative_view()
                assert _wait_until(qapp, lambda window=window: window._v2_cloud_snapshot is not None, timeout=10)
                assert window._v2_cloud_change_worker.isRunning()
                assert _wait_until(qapp, lambda window=window:
                    window._v2_permission_snapshot_state == "ready", timeout=10)

            if acceptance_lane == "project_fields":
                from tests.project_fields_acceptance import accept_project_fields

                release_first_ack.set()
                async def project_worker():
                    while not worker_stop.is_set():
                        result = await repository.run_queued_compute_jobs(max_jobs=1)
                        assert not result.failed, result.model_dump()
                        await asyncio.sleep(.01)
                worker_future = asyncio.run_coroutine_threadsafe(project_worker(), loop)
                try:
                    expected = accept_project_fields(windows, runtimes, qapp, repository, run, record_property)
                except AssertionError:
                    print("Read failure origins", read_failures[-2:])
                    async def inspect_fixture():
                        async with repository._pool.connection() as conn:
                            data = await (await conn.execute("""select job.status, job.job_type, m.entity_type,
                                   job.request_scope->'financial_scope_pending' as pending, job.attempts
                                from business_compute_jobs job left join business_mutations m using (audit_id)
                                order by job.created_at desc limit 12""")).fetchall()
                            for job in data:
                                print("CHECK-JOB", tuple(dict(job).values()))
                    run(inspect_fixture())
                    if worker_future.done():
                        worker_future.result()
                    raise
                spawn = multiprocessing.get_context("spawn")
                receive, send = spawn.Pipe(duplex=False)
                cold = spawn.Process(target=_cold_desktop_readback, args=(send, base_url,
                    str(tmp_path / "cold-project-fields"), None, None, None, expected))
                cold.start()
                send.close()
                try:
                    assert _wait_until(qapp, receive.poll, timeout=50), "Cold project-fields GUI produced no result"
                    result = receive.recv()
                    assert result["status"] == "passed", result
                    cold.join(timeout=15)
                    assert cold.exitcode == 0
                    record_property("cold_project_fields_readback", result)
                finally:
                    if cold.is_alive():
                        cold.terminate()
                        cold.join(timeout=5)
                    receive.close()
                return

            originals = [window._v2_cloud_snapshot for window in windows]
            original_payloads = [copy.deepcopy(snapshot.payload) for snapshot in originals]
            models = [window._v2_dyn_grid.grid_model() for window in windows]
            fields = ("recognized_cost_code", "split_amount")
            rows = [[row.row_id for row in model.rows() if field in (row.editable_override or ())]
                    for model, field in zip(models, fields, strict=True)]
            assert all(len(items) == 2 for items in rows)

            def cell(index, row, field=None):
                model = models[index]
                column = next(i for i, value in enumerate(model.columns()) if value.key == (field or fields[index]))
                return model.index(model.row_for_id(rows[index][row]), column)

            heartbeat.start()
            started = time.perf_counter()
            acknowledgments = []
            assert windows[0]._v2_undo_stack.store.read_all(("local", "desktop-a")) == ()
            # The reported failure is the first code edit after startup, not
            # a code edit preceded by a successful remark mutation.
            assert models[0].setData(cell(0, 0), "01-01-0020")
            # Hold the real HTTP result until the same committed edit arrives
            # through SSE. It must not launch a competing read which its ACK
            # would invalidate midway through snapshot verification.
            assert _wait_until(qapp, lambda: first_signal_received.is_set() and first_ack_held.is_set(), timeout=10)
            assert windows[0]._v2_cloud_active_mutation is not None
            assert windows[0]._v2_cloud_snapshot_worker is None
            assert windows[0]._v2_cloud_loading_scope is None
            assert models[0].flags(cell(0, 0)) & Qt.ItemFlag.ItemIsEditable
            assert windows[0]._v2_cloud_snapshot.payload == original_payloads[0]
            # A separate desktop process opens the pre-ACK encrypted journal,
            # rotates its session, and confirms that exact real commit through
            # HTTP. It must not submit the original write a second time.
            spawn = multiprocessing.get_context("spawn")
            receive, send = spawn.Pipe(duplex=False)
            cold_recovery = spawn.Process(target=_cold_desktop_readback, args=(send, base_url,
                str(tmp_path / "cold-recovery"), None, None, str(windows[0]._v2_undo_stack.store.path)))
            cold_recovery.start()
            send.close()
            try:
                assert _wait_until(qapp, receive.poll, timeout=30), "Cold pending recovery produced no result"
                recovery_result = receive.recv()
                assert recovery_result["status"] == "passed", recovery_result
                cold_recovery.join(timeout=10)
                assert cold_recovery.exitcode == 0
                assert len(mutation_requests) == 1, "cold recovery replayed the original write"
                record_property("cold_pending_recovery", recovery_result)
            finally:
                if cold_recovery.is_alive():
                    cold_recovery.terminate()
                    cold_recovery.join(timeout=5)
                receive.close()
            assert models[0].setData(cell(0, 0, "remark"), "first leaf note")
            assert len(windows[0]._v2_cloud_mutation_queue) == 1
            release_first_ack.set()
            assert _wait_until(qapp, lambda: windows[0]._v2_cloud_active_mutation is None
                and not windows[0]._v2_cloud_mutation_queue
                and len(windows[0]._v2_cloud_leaf_edit_acks) == 2
                and bool(models[0].flags(cell(0, 0)) & Qt.ItemFlag.ItemIsEditable), timeout=10), (
                    windows[0]._v2_cloud_last_mutation_error, windows[0]._v2_cloud_page_unavailable_reason)
            assert len(mutation_requests) == 2 and all(status == 200 for _, status in mutation_requests)
            record_property("first_start_code_then_queued_remark", "two real HTTP commits")
            assert models[0].data(cell(0, 0, "remark")) == "first leaf note"
            for index, value in enumerate(("01-01-0020", "75")):
                before = time.perf_counter()
                assert models[index].setData(cell(index, 0), value)
                record_property(f"desktop_{index}_input_return_seconds", time.perf_counter() - before)
                assert _wait_until(qapp, lambda index=index: windows[index]._v2_cloud_active_mutation is None
                    and (index == 1 or bool(windows[index]._v2_cloud_leaf_edit_acks)
                         and bool(models[index].flags(cell(index, 1)) & Qt.ItemFlag.ItemIsEditable)), timeout=10), (
                        index, windows[index]._v2_cloud_last_mutation_error,
                        windows[index]._v2_cloud_page_unavailable_reason,
                        windows[index]._v2_cloud_leaf_edit_acks,
                        windows[index].__dict__.get('_v2_cloud_sse_unavailable_reason'),
                        windows[index].__dict__.get('_v2_cloud_loading_scope'))
                record_property(f"desktop_{index}_ack_seconds", time.perf_counter() - before)
                if index == 0:
                    assert models[0].data(cell(0, 0)) == "01-01-0020 Changed"
                    assert models[0].data(cell(0, 0), models[0].SEMANTIC_EDIT_ROLE) == "01-01-0020"
                    assert _wait_until(qapp, lambda: bool(models[0].flags(cell(0, 0, "remark"))
                                                         & Qt.ItemFlag.ItemIsEditable), timeout=10), {
                        "error": windows[0]._v2_cloud_last_mutation_error,
                        "publication": windows[0]._v2_cloud_page_unavailable_reason,
                        "stream": windows[0].__dict__.get("_v2_cloud_sse_unavailable_reason"),
                        "acks": windows[0]._v2_cloud_leaf_edit_acks,
                    }
                    assert models[0].setData(cell(0, 0, "remark"), "updated leaf note")
                    assert _wait_until(qapp, lambda: windows[0]._v2_cloud_active_mutation is None
                        and bool(models[0].flags(cell(0, 0)) & Qt.ItemFlag.ItemIsEditable), timeout=10)
                    assert models[0].data(cell(0, 0, "remark")) == "updated leaf note"
                    assert models[0].data(cell(0, 1, "remark")) != "updated leaf note"
                    assert len(windows[0]._v2_cloud_leaf_edit_acks) == 2, "Each field retains its own ACK and SSE identity"
                acknowledgments.append(copy.deepcopy(windows[index]._v2_cloud_leaf_edit_acks))
            # Code edits allow the next independent record before publication.
            # Amounts retain the existing candidate/financial revalidation fence.
            # An unrelated contiguous SSE can advance the verified event cursor
            # by replacing the envelope. Its financial generation must stay put.
            for window, snapshot in zip(windows, originals, strict=True):
                current = window._v2_cloud_snapshot
                assert current.revision == snapshot.revision
                assert current.content_hash == snapshot.content_hash
                assert current.payload == snapshot.payload

            async def work():
                while not worker_stop.is_set():
                    result = await repository.run_queued_compute_jobs(max_jobs=1)
                    assert not result.failed, result.model_dump()
                    await asyncio.sleep(0.01)

            worker_future = asyncio.run_coroutine_threadsafe(work(), loop)
            assert _wait_until(qapp, lambda: all(window._v2_cloud_snapshot.content_hash != original.content_hash
                and not window._v2_cloud_leaf_edit_acks and window._v2_cloud_loading_scope is None
                and not window._v2_cloud_page_unavailable_reason
                for window, original in zip(windows, originals, strict=True)), timeout=45), [
                    (window._v2_cloud_last_mutation_error, window._v2_cloud_page_unavailable_reason) for window in windows]
            heartbeat.stop()
            record_property("both_desktops_latest_seconds", time.perf_counter() - started)
            gaps = [right - left for left, right in zip(beats, beats[1:], strict=False)]
            assert len(gaps) > 10 and max(gaps) < 1.0, gaps
            record_property("qt_heartbeat_max_gap_seconds", max(gaps))
            assert not worker_future.done(), worker_future.result() if worker_future.done() else None

            for index, window in enumerate(windows):
                snapshot = window._v2_cloud_snapshot
                assert snapshot.event_sequence > originals[index].event_sequence
                assert originals[index].payload == original_payloads[index]
                assert not window._v2_cloud_last_mutation_error
                descriptor_ids = {ack["identity"][1] for ack in acknowledgments[index].values()}
                current_descriptors = [metadata["field_mutations"][fields[index]]
                    for metadata in window._v2_cloud_row_metadata.values()
                    if fields[index] in metadata.get("field_mutations", {})]
                if index == 0:
                    assert len(descriptor_ids) == 1
                    assert descriptor_ids <= {descriptor["entity_id"] for descriptor in current_descriptors}
                other = runtimes[1-index].load_authoritative_snapshot(CloudScope(
                    list(users)[1-index], "local", f"project-{index+1}", "cost_code"))
                assert other.manifest.content_hash == snapshot.content_hash == canonical_snapshot_content_hash(other.payload)
                assert other.manifest.event_sequence == snapshot.event_sequence
                from costflow.services.project_fact_views import build_project_view_native

                facts, digest, _, _ = provider.project_runtime_snapshot(
                    project_id=f"project-{index+1}", view_key="project_facts", metadata_only=False)
                summary = build_project_view_native(facts, "cost_summary_detail", expected_hash=digest,
                    expected_org_id="local", expected_project_id=f"project-{index+1}")
                assert summary["rows"][0]["values"]["csd_cost"] == (200 if index == 0 else 175)

            async def verify():
                async with repository._pool.connection() as conn:
                    sources = [dict(row) for row in await (await conn.execute(
                        "select * from source_transactions order by source_key,record_key")).fetchall()]
                    leaves = await (await conn.execute("select recognized_project_id,recognized_cost_code,split_amount "
                        "from business_flow_projection_leaf_rows where is_leaf order by record_key")).fetchall()
                    notes = await (await conn.execute("select count(*) as n from split_rows "
                        "where leaf_overrides_json::jsonb->>'remark'='updated leaf note'")).fetchone()
                    pending = await (await conn.execute("select count(*) as n from business_compute_jobs "
                        "where status not in ('succeeded','cancelled')")).fetchone()
                assert sources == original_sources
                assert len(leaves) == 4 and pending["n"] == 0
                assert sum(float(row["split_amount"]) for row in leaves if row["recognized_project_id"] == "project-1") == 200
                assert sum(float(row["split_amount"]) for row in leaves if row["recognized_project_id"] == "project-2") == 175
                assert sum(row["recognized_cost_code"] == "01-01-0020" for row in leaves) == 1
                assert notes["n"] == 1

            run(verify())
            # The reported subject pending-cost edit must cross the same real
            # desktop -> HTTP -> database -> job -> independent-reader chain.
            pending_field = "subject_unincurred_dynamic_cost"
            model = models[0]
            pending_rows = [row for row in model.rows() if row.row_id == "scope:01-01-0000"
                            and pending_field in (row.editable_override or ())]
            assert len(pending_rows) == 1, "The target subject pending-cost header is not editable"
            pending_row = pending_rows[0]
            pending_descriptor = windows[0]._v2_cloud_row_metadata[pending_row.row_id]["field_mutations"][pending_field]
            pending_index = model.index(model.row_for_id(pending_row.row_id),
                next(i for i, column in enumerate(model.columns()) if column.key == pending_field))
            before_pending_hash = windows[0]._v2_cloud_snapshot.content_hash
            # Reproduce the production ACL failure, retain its exact pending
            # request, and recover only through the user's retry-menu action.
            from psycopg import Connection, conninfo, sql
            options = conninfo.conninfo_to_dict(postgres_dsn)["options"]
            with Connection.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=options) as admin:
                schema = admin.execute("select current_schema()").fetchone()[0]
                admin.execute(sql.SQL("revoke insert, update on {}.cloud_cost_code_overrides from costflow_business")
                              .format(sql.Identifier(schema)))
            assert model.setData(pending_index, "125", Qt.ItemDataRole.EditRole)
            history = windows[0]._v2_undo_stack
            assert _wait_until(qapp, lambda: bool(history.pending) and history.worker is None
                and windows[0]._v2_cloud_active_mutation is None, timeout=15)
            original_pending = copy.deepcopy(history.pending)
            retry_key = original_pending["idempotency_key"]
            assert (retry_key, 500) in mutation_requests
            assert history.blocks_new_edits()
            assert [(entry[2], entry[3]) for entry in mutation_transport
                    if entry[0] == retry_key and entry[1] == "response"] == [(500, "close")]

            async def retry_commit_counts():
                async with repository._pool.connection() as conn:
                    row = await (await conn.execute(
                        "select (select count(*) from business_mutations where idempotency_key=%s) as mutations, "
                        "(select count(*) from business_mutation_batches where idempotency_key=%s) as batches",
                        (retry_key, retry_key))).fetchone()
                    return dict(row)

            before_retry_receipts = run(retry_commit_counts())
            assert before_retry_receipts == {"mutations": 0, "batches": 0}
            with Connection.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=options) as admin:
                migration = Path("business_api/sql/089_cost_code_override_runtime_write.sql").read_text(encoding="utf-8")
                admin.execute(migration.replace("public.", '"' + schema + '".'))
            menu = windows[0].btn_undo_tb.menu()
            menu._populate()
            assert menu._content._targets == [-1]
            assert _wait_until(qapp, history._available, timeout=5), (
                history.identity, history._scope(), bool(history.worker),
                bool(windows[0]._v2_cloud_mutation_worker))
            retry_observations = []
            show_error = history._show_error
            def capture_retry_error(error):
                retry_observations.append((type(error).__name__, str(error), getattr(error, "code", None)))
                show_error(error)
            monkeypatch.setattr(history, "_show_error", capture_retry_error)
            set_index = history.setIndex
            def capture_retry_click(target):
                retry_observations.append(("click", target, history._available(), bool(history.worker),
                                           history.identity == history._scope()))
                set_index(target)
            monkeypatch.setattr(history, "setIndex", capture_retry_click)
            menu._content._list.itemClicked.emit(menu._content._list.item(0))
            retry_completed = _wait_until(qapp, lambda: history.worker is None and history.pending is None, timeout=15)
            retry_receipts = run(retry_commit_counts())
            record_property("acl_retry_transport", {
                "before_receipts": before_retry_receipts, "after_receipts": retry_receipts,
                "starts": [entry for entry in mutation_starts if entry[0] == retry_key],
                "transport": [entry for entry in mutation_transport if entry[0] == retry_key],
                "completed": retry_completed, "pending": bool(history.pending),
            })
            assert retry_completed, (
                bool(history.pending), bool(history.worker), windows[0].lbl_table_hint.text(),
                [(key, status) for key, status in mutation_requests if key == retry_key], retry_observations,
                before_retry_receipts, retry_receipts,
                [entry for entry in mutation_starts if entry[0] == retry_key],
                [entry for entry in mutation_transport if entry[0] == retry_key])
            assert sum(retry_receipts.values()) == 1
            assert [(key, status) for key, status in mutation_requests if key == retry_key] == [
                (retry_key, 500), (retry_key, 200)]
            assert _wait_until(qapp, lambda: windows[0]._v2_cloud_active_mutation is None
                and windows[0]._v2_cloud_snapshot.content_hash != before_pending_hash
                and not windows[0]._v2_cloud_page_unavailable_reason, timeout=45), (
                    windows[0]._v2_cloud_last_mutation_error,
                    windows[0]._v2_cloud_page_unavailable_reason)
            async def verify_pending_override():
                async with repository._pool.connection() as conn:
                    row = await (await conn.execute(
                        "select override_value from cloud_cost_code_overrides "
                        "where org_id='local' and project_id='project-1' "
                        "and cost_code=%s and field_key='unincurred'",
                        (pending_descriptor["payload"]["cost_code"],))).fetchone()
                    assert row is not None and float(row["override_value"]) == 125
                    count = await (await conn.execute(
                        "select count(*) as n from business_mutations where idempotency_key=%s", (retry_key,))).fetchone()
                    assert count["n"] == 1
            run(verify_pending_override())
            # Projection and SSE may publish after the mutation ACK. Poll the
            # independent HTTP reader for the terminal value, not an earlier
            # hash transition from another queued job.
            peer = {}
            def peer_has_pending_value():
                # A window returning to a previously cached project must
                # perform the online manifest check used by view navigation.
                independent = runtimes[1].revalidate_authoritative_snapshot(
                    CloudScope("desktop-b", "local", "project-1", "cost_code"))
                value = next(row for row in independent.payload["rows"]
                             if row["row_key"] == pending_row.row_id)["values"][pending_field]
                peer["last_value"] = value
                peer["last_hash"] = independent.manifest.content_hash
                if float(str(value or 0).replace(",", "")) == 125:
                    peer["snapshot"] = independent
                    return True
                return False
            assert _wait_until(qapp, peer_has_pending_value, timeout=20), (
                pending_row.row_id, peer.get("last_value"))
            assert _wait_until(qapp, lambda: windows[0]._v2_cloud_snapshot.content_hash
                == peer["snapshot"].manifest.content_hash, timeout=15)

            vendor_field = "recognized_vendor_name"
            vendor_rows = [row for row in model.rows()
                           if not row.is_group and vendor_field in (row.editable_override or ())]
            assert len(vendor_rows) == 2
            vendor_row_id = vendor_rows[0].row_id
            vendor_index = model.index(model.row_for_id(vendor_row_id),
                next(i for i, column in enumerate(model.columns()) if column.key == vendor_field))
            assert model.flags(vendor_index) & Qt.ItemFlag.ItemIsEditable
            assert model.setData(vendor_index, "Alternate supplier", Qt.ItemDataRole.EditRole)
            def supplier_published():
                try:
                    independent = runtimes[1].revalidate_authoritative_snapshot(
                        CloudScope("desktop-b", "local", "project-1", "cost_code"))
                except CloudRuntimeError as error:
                    if error.code in {"runtime_snapshot_pending", "runtime_transfer_pending"}:
                        return False
                    raise
                item = next(row for row in independent.payload["rows"] if row["row_key"] == vendor_row_id)
                return item["values"].get(vendor_field) == "Alternate supplier"
            assert _wait_until(qapp, supplier_published, timeout=30), windows[0]._v2_cloud_last_mutation_error
            async def verify_supplier():
                descriptor = windows[0]._v2_cloud_row_metadata[vendor_row_id]["field_mutations"][vendor_field]
                async with repository._pool.connection() as conn:
                    row = await (await conn.execute(
                        "select leaf_overrides_json::jsonb->>'recognized_vendor_name' as name, "
                        "leaf_overrides_json::jsonb->>'recognized_vendor_id' as vendor_id "
                        "from split_rows where org_id='local' and row_id=%s",
                        (descriptor["entity_id"],))).fetchone()
                    assert dict(row) == {"name": "Alternate supplier", "vendor_id": "vendor-b"}
            run(verify_supplier())

            # Seed one disposable contract through the real API, then delete
            # it using the actual toolbar button and live permission snapshot.
            contract_id = "desktop-delete-contract"
            create_id = uuid.uuid4().hex
            response = httpx.post(base_url + "/mutations", trust_env=False, headers={
                "Authorization": "Bearer desktop-a", "X-CostFlow-Actor-Session-Id": "session-desktop-a",
                "X-CostFlow-Client-Version": "2.4.7", "Idempotency-Key": create_id}, json={
                    "operation": "upsert", "entity_type": "contract_ledger", "entity_id": contract_id,
                    "expected_revision": 0, "client_mutation_id": create_id,
                    "payload": {"project_id": "project-1", "contract_no": "HOTFIX-TEST",
                                "contract_name": "Disposable acceptance contract", "contract_amount": 0}})
            assert response.status_code == 200, response.text
            windows[0]._v2_on_view_mode_changed(ViewMode.CONTRACT_LEDGER)
            def contract_visible():
                if worker_future.done():
                    worker_future.result()
                snapshot = windows[0]._v2_cloud_snapshot
                return (snapshot is not None and snapshot.scope.view_key == "contract_ledger"
                    and windows[0]._v2_dyn_grid.grid_model().row_for_id(contract_id) is not None
                    and windows[0]._v2_cloud_loading_scope is None)
            assert _wait_until(qapp, contract_visible, timeout=30), windows[0]._v2_cloud_last_mutation_error
            ledger_model = windows[0]._v2_dyn_grid.grid_model()
            windows[0]._v2_dyn_grid.selectRow(ledger_model.row_for_id(contract_id))
            monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
            notices = []
            monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: notices.append(args))
            button = windows[0]._v2_top_toolbar.btn_master_del_row
            assert button.isEnabled() and not button.isHidden()
            button.click()
            assert _wait_until(qapp, lambda: windows[0]._v2_cloud_active_mutation is None
                and windows[0]._v2_dyn_grid.grid_model().row_for_id(contract_id) is None, timeout=30), (
                    windows[0]._v2_cloud_last_mutation_error, notices)
            assert notices == []
            async def verify_deleted_contract():
                async with repository._pool.connection() as conn:
                    row = await (await conn.execute(
                        "select is_deleted from cloud_contract_ledger where org_id='local' and id=%s",
                        (contract_id,))).fetchone()
                    assert row is not None and row["is_deleted"] == 1
            run(verify_deleted_contract())
            independent = runtimes[1].revalidate_authoritative_snapshot(
                CloudScope("desktop-b", "local", "project-1", "contract_ledger"))
            assert contract_id not in {row["row_key"] for row in independent.payload["rows"]}
            context = multiprocessing.get_context("spawn")
            parent_pipe, child_pipe = context.Pipe()
            cold = context.Process(target=_cold_desktop_readback,
                args=(child_pipe, base_url, str(tmp_path / "cold-desktop"), vendor_row_id, contract_id))
            cold.start()
            child_pipe.close()
            try:
                assert _wait_until(qapp, parent_pipe.poll, timeout=50), "Cold GUI process produced no result"
                cold_result = parent_pipe.recv()
                assert cold_result["status"] == "passed", cold_result
                assert cold_result["pid"] != os.getpid()
                cold.join(timeout=15)
                assert cold.exitcode == 0, cold.exitcode
                record_property("cold_source_gui_readback", cold_result)
            finally:
                if cold.is_alive():
                    cold.terminate()
                    cold.join(timeout=5)
                parent_pipe.close()
            record_property("fixture", "four real sources; two Qt desktops; loopback HTTP; automatic SSE; real PG jobs and OCC")
            worker_stop.set()
            worker_future.result(timeout=10)
            for window in windows:
                window._v2_cancel_cloud_change_listener()
            for runtime in runtimes:
                runtime.close()
            peer_fixture.close()
            peer_fixture = None
    finally:
        failed = sys.exc_info()[0] is not None
        if failed:
            # A native teardown failure must not erase the first failed
            # financial/ACK/SSE assertion from the captured diagnostic log.
            traceback.print_exc()
        release_first_ack.set()
        heartbeat.stop()
        worker_stop.set()
        worker_error = None
        if worker_future is not None:
            try:
                worker_future.result(timeout=15)
            except Exception as error:
                worker_error = error
        for window in windows:
            if window is loaded_window or peer_fixture is not None:
                window._v2_cancel_cloud_change_listener()
        for runtime in runtimes:
            runtime.close()
        if peer_fixture is not None:
            peer_fixture.close()
        server.should_exit = True
        thread.join(timeout=12)
        sock.close()
        provider.close()
        assert not thread.is_alive() and not errors, errors
        if worker_error is not None and not failed:
            raise worker_error

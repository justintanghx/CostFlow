"""Two real desktop windows over loopback HTTP/SSE and production PostgreSQL OCC."""

import asyncio
import copy
import selectors
import socket
import sys
import threading
import time
import traceback
import uuid

import httpx
import pytest
import uvicorn
from PyQt6.QtCore import Qt, QTimer

from business_api.app import create_app
from business_api.change_events import PostgresChangeEventStore
from business_api.config import Settings
from business_api.deferred_project_publication import DEFERRED_PUBLICATION_MODE
from business_api.impact import ImpactGraph
from business_api.models import SourceImportRequest, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.cloud_runtime import (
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


def test_two_desktops_edit_code_and_amount_without_waiting_for_other_project(
        postgres_dsn, monkeypatch, loaded_window, qapp, tmp_path, sample_source_bundle, record_property):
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
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                               "values('local','project-2','1049 Willow Road')")
            await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values "
                "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                "('local','01-01-0010','Original',3),('local','01-01-0020','Changed',3)")
            await conn.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                               "values(1,'desktop-contracts','recalculate_contract_rollups',0)")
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
                adapter = HttpxCloudRuntimeAdapter(base_url=base_url,
                    token_provider=lambda account=account: account,
                    session_id_provider=lambda account=account: f"session-{account}",
                    session_registrar=lambda account=account: SessionReady(account, f"session-{account}", True),
                    client=httpx.Client(trust_env=False))
                runtime = HttpCloudRuntime(adapter,
                    cache=VerifiedSnapshotStore(tmp_path / f"cache-{account}.sqlite", protector=_Protector()))
                runtimes.append(runtime)
                if number == 1:
                    submit = adapter.submit_mutation
                    def hold_first_ack(command, *, submit=submit, **kwargs):
                        result = submit(command, **kwargs)
                        if not first_ack_held.is_set():
                            first_ack_held.set()
                            assert release_first_ack.wait(10), "first ACK was not released"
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
            assert models[0].setData(cell(0, 0, "remark"), "first leaf note")
            # Hold the real HTTP result until the same committed edit arrives
            # through SSE. It must not launch a competing read which its ACK
            # would invalidate midway through snapshot verification.
            assert _wait_until(qapp, lambda: first_signal_received.is_set() and first_ack_held.is_set(), timeout=10)
            assert windows[0]._v2_cloud_active_mutation is not None
            assert windows[0]._v2_cloud_snapshot_worker is None
            assert windows[0]._v2_cloud_loading_scope is None
            assert not models[0].flags(cell(0, 0)) & Qt.ItemFlag.ItemIsEditable
            assert windows[0]._v2_cloud_snapshot.payload == original_payloads[0]
            release_first_ack.set()
            assert _wait_until(qapp, lambda: windows[0]._v2_cloud_active_mutation is None
                and bool(windows[0]._v2_cloud_leaf_edit_acks)
                and bool(models[0].flags(cell(0, 0)) & Qt.ItemFlag.ItemIsEditable), timeout=10), (
                    windows[0]._v2_cloud_last_mutation_error, windows[0]._v2_cloud_page_unavailable_reason)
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
            pending_rows = [row for row in model.rows() if row.row_id == "scope:01-01-0020"
                            and pending_field in (row.editable_override or ())]
            assert len(pending_rows) == 1, "The target subject pending-cost header is not editable"
            pending_row = pending_rows[0]
            pending_descriptor = windows[0]._v2_cloud_row_metadata[pending_row.row_id]["field_mutations"][pending_field]
            pending_index = model.index(model.row_for_id(pending_row.row_id),
                next(i for i, column in enumerate(model.columns()) if column.key == pending_field))
            before_pending_hash = windows[0]._v2_cloud_snapshot.content_hash
            assert model.setData(pending_index, "125", Qt.ItemDataRole.EditRole)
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
        if sys.exc_info()[0] is not None:
            # A native teardown failure must not erase the first failed
            # financial/ACK/SSE assertion from the captured diagnostic log.
            traceback.print_exc()
        release_first_ack.set()
        heartbeat.stop()
        worker_stop.set()
        if worker_future is not None:
            worker_future.result(timeout=15)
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

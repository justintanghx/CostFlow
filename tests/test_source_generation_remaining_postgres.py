"""Prepared remaining qualification; requires a separately authorized disposable PG.

Real HTTP/PG/client code, synthetic bearer identities, no real Lark or devices.
Do not count preparation or collection as executed acceptance.
"""
import asyncio
import json
import selectors
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from psycopg import connect, sql

from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_source_generation_lease_postgres import _install_refresh_schema
from tests.test_source_generation_matrix_postgres import HEADERS, _app, _snapshot

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.gate_c


@contextmanager
def _serve(app, *, lose_commit=False):
    """Observe real requests and optionally truncate one committed TCP response."""
    import httpx
    import uvicorn

    calls = []
    class Boundary:
        dropped = False

        async def __call__(self, scope, receive, send):
            http = scope["type"] == "http"
            if http:
                calls.append((scope["method"], scope["path"], time.monotonic()))
            drop = (http and lose_commit and not self.dropped and scope["path"] == "/source/delta"
                    and not scope.get("query_string"))
            async def forward(message):
                if drop and message["type"] == "http.response.body":
                    self.dropped = True
                    await send({**message, "body": message.get("body", b"")[:1], "more_body": True})
                    raise RuntimeError("isolated synthetic response loss after application commit")
                await send(message)
            await app(scope, receive, forward)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    server = uvicorn.Server(uvicorn.Config(Boundary(), log_level="critical", access_log=False))
    def serve():
        # Psycopg async requires a selector loop on Windows as well as Linux.
        loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(server.serve(sockets=[sock]))
        finally:
            loop.close()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(.01)
    assert server.started
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=20) as http:
            yield http, calls
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()
        assert not thread.is_alive()


def _capture(http, directory, *, heartbeat=False, user="user-1", session="session-1"):
    from costflow.services.business_api_client import BusinessApiClient
    from costflow.services.source_refresh import AutomaticSourceCapture

    client = BusinessApiClient(base_url=str(http.base_url).rstrip("/"), token_provider=lambda: user,
        version_provider=lambda: "2.4.7", actor_session_id_provider=lambda: session,
        diagnostics_enabled=False)
    return AutomaticSourceCapture(client, source_key="speed_lark", session_id=session,
                                  download_root=str(directory), heartbeat=heartbeat).start()


def _workbook(path, amount):
    """Three real Speed sheets consumed by the unchanged official parser."""
    from openpyxl import Workbook

    from costflow.integrations.source_ingestion import SOURCE_TO_EXPECTED_SHEETS

    book = Workbook()
    book.remove(book.active)
    for name in SOURCE_TO_EXPECTED_SHEETS["speed_lark"]:
        sheet = book.create_sheet(name)
        sheet.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
    sheet = book["Construction Cost Request"]
    for column, value in ((1, "synthetic-42"), (2, "Approved"), (12, "12345 Synthetic Ave"),
                          (14, str(amount)), (50, str(amount))):
        sheet.cell(2, column).value = value
    sheet["CW1"], sheet["CW2"] = "Submitted at", "2026-01-01 00:00"
    book.save(path)
    book.close()


@contextmanager
def _lifecycle(http, capture, tmp_path, amount, *, transport_retries=0):
    from costflow.db import Database, SettingsDAO
    from costflow.services.business_api_source_imports import (
        BusinessApiSourceImportLifecycle,
        _clear_pending_identity,
        _pending_identity_slot,
        _save_pending_identity,
    )
    from costflow.services.raw_file_import_client import (
        HttpxRawImportTransport,
        RawFileImportClient,
        RawImportRequest,
    )
    from costflow.services.source_delta import SourceDeltaWorker

    path = Path(capture.download_dir) / "synthetic-export.xlsx"
    _workbook(path, amount)
    capture.bind_file(str(path))
    db = Database(str(tmp_path / f"pending-{capture.info['run_id']}.sqlite"), device_settings_only=True)
    fallback = {}
    invalidated = []
    slot = _pending_identity_slot(org_id="local", import_type="source_speed_lark", file_path=str(path))
    slot += "." + capture.info["run_id"]
    _save_pending_identity(db, fallback, slot, {"idempotency_key": capture.info["commit_idempotency_key"],
        "base_revision": capture.info["base_revision"], "protocol": "source.delta.v1"})
    request = RawImportRequest(import_type="source_speed_lark", file_path=str(path), org_id="local",
        actor_session_id=capture.session_id, idempotency_key=capture.info["commit_idempotency_key"],
        base_revision=capture.info["base_revision"], client_version="2.4.7", capture=capture)
    raw = RawFileImportClient(base_url=str(http.base_url).rstrip("/"), token_provider=lambda: capture.info["user_id"],
                             transport=HttpxRawImportTransport(), retries=transport_retries, timeout_seconds=15)
    worker = SourceDeltaWorker(raw, request, source_key="speed_lark")
    lifecycle = BusinessApiSourceImportLifecycle(worker, capture=capture,
        invalidate_caches=lambda: invalidated.append(True),
        clear_pending_identity=lambda: _clear_pending_identity(db, fallback, slot))
    try:
        assert SettingsDAO(db).get(slot, "")
        yield lifecycle, worker, lambda: SettingsDAO(db).get(slot, ""), invalidated
    finally:
        capture.stop_heartbeat()
        db.close()


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("cancel,transport_retries,result_reads", [(False, 0, 1), (False, 1, 0), (True, 0, 0)])
def test_formal_worker_tcp_loss_recovery_or_cancel_clears_real_pending(postgres_dsn, tmp_path, cancel, transport_retries, result_reads):
    from costflow.services.raw_file_import_client import ImportCancelled

    _install_refresh_schema(postgres_dsn)
    with _serve(_app(postgres_dsn, real_sessions=True), lose_commit=not cancel) as (http, calls):
        capture = _capture(http, tmp_path)
        with _lifecycle(http, capture, tmp_path, 2000, transport_retries=transport_retries) as (lifecycle, worker, pending, invalidated):
            assert lifecycle.preview()["status"] == "awaiting_confirmation"
            before = _snapshot(postgres_dsn)
            if cancel:
                lifecycle.request_cancel()
                assert lifecycle.cancel_preview()["status"] == "cancelled"
                with pytest.raises(ImportCancelled):
                    lifecycle.confirm()
                assert not invalidated and not pending()
                assert not any(path == "/source/delta/result" for _, path, _ in calls)
                with connect(postgres_dsn) as conn:
                    assert conn.execute("select count(*) from source_transactions").fetchone() == (0,)
                    assert conn.execute("select state->>'status' from business_source_refresh_runs").fetchone() == ("cancelled",)
                assert _snapshot(postgres_dsn)["source_transactions"] == before["source_transactions"]
            else:
                result = lifecycle.confirm()
                assert result["status"] == "succeeded" and not result["source_conflicts"]
                assert not pending() and invalidated == [True]
                assert sum(path == "/source/delta/result" for _, path, _ in calls) == result_reads
                committed = _snapshot(postgres_dsn)
                assert worker.confirm() == result
                assert _snapshot(postgres_dsn) == committed
                with connect(postgres_dsn) as conn:
                    assert conn.execute("select amount from source_transactions").fetchone() == ("2000",)


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_real_120_second_lease_and_30_second_capture_heartbeat(postgres_dsn, tmp_path, record_property):
    from business_api.source_refresh import LEASE_SECONDS

    assert LEASE_SECONDS == 120
    _install_refresh_schema(postgres_dsn)
    with _serve(_app(postgres_dsn, real_sessions=True)) as (http, calls):
        capture = _capture(http, tmp_path, heartbeat=True)
        started = time.monotonic()
        initial_deadline = capture.info["lease_until"]
        try:
            # Actual 125 seconds. Neither client Event.wait(30), server lease,
            # nor the database clock is shortened or monkeypatched.
            while time.monotonic() - started < 125:
                time.sleep(max(0, min(5, 125 - (time.monotonic() - started))))
                capture.check()
            current = capture._operation("read")
            assert current["status"] == "collecting" and current["lease_until"] > initial_deadline
            renews = [when for _, path, when in calls if path == f"/source/refresh/{capture.info['run_id']}"]
            # Includes the final explicit read; the first four requests must
            # have come from the unchanged periodic heartbeat.
            assert len(renews) >= 5
            intervals = [renews[0] - started, *[b - a for a, b in zip(renews[:3], renews[1:4], strict=True)]]
            assert all(27 <= seconds <= 45 for seconds in intervals), intervals
            record_property("actual_wait_seconds", round(time.monotonic() - started, 3))
            record_property("heartbeat_intervals_seconds", json.dumps(intervals))
        finally:
            capture.close("cancelled")


def _scalar_snapshot(dsn):
    tables = ("split_rows", "business_flow_projection_leaf_rows", "business_mutations", "business_compute_jobs",
              "business_change_events", "business_project_financial_heads", "business_project_content_heads",
              "business_project_runtime_snapshots", "business_edit_history")
    with connect(dsn) as conn:
        return {table: conn.execute(sql.SQL("select to_jsonb(t) from {} t order by to_jsonb(t)::text")
                    .format(sql.Identifier(table))).fetchall() for table in tables}


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("money", [False, True])
def test_atomic_scalar_note_recognition_amount_routing_and_idempotence(postgres_dsn, monkeypatch, money):
    from business_api.deferred_project_publication import DEFERRED_PUBLICATION_MODE
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from tests.test_deferred_project_publication_postgres import _admit
    from tests.test_lark_parent_identity_postgres import commit, finish_jobs, test_row
    from tests.test_leaf_flow_projection_jobs import _cost_code_rows, _project_rows, _source_row

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1" if money else "0")

    async def scenario():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            from business_api.authority_jobs import recalculate_contract_rollups
            from business_api.postgres_read_models import PostgresReadModelProvider
            from costflow.services.project_fact_views import build_project_view_native
            from costflow.services.project_facts import project_facts_content_hash

            async with repo._pool.connection() as conn:
                for p in _project_rows():
                    await conn.execute("insert into cloud_project_master(org_id,project_id,project_number,project_name) values('local',%s,%s,%s)",
                                       (p["project_id"], p["project_number"], p["project_name"]))
                    await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                       "values('local',%s,'yes')", (p["project_id"],))
                for c in _cost_code_rows():
                    await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                                       (c["code"], c["description"], c["level"]))
                async with conn.cursor() as cur:
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["P1", "P2"], "job_type": "recalculate_contract_rollups"})
            source = {**test_row(amount="100", status="Approved"), **{k: v for k, v in _source_row().items()
                if k not in {"source_key", "record_key", "source_batch_id", "revision"}}}
            await commit(repo, [source], 0)
            await finish_jobs(repo)
            async with repo._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                                                          before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            _admit(postgres_dsn, project="P1")
            await finish_jobs(repo)
            user = UserContext(user_id="test", role="super_admin")
            with connect(postgres_dsn) as conn:
                identity, revision = conn.execute("select row_id,output_revision from business_flow_projection_leaf_rows "
                    "where is_leaf and recognized_project_id='P1'").fetchone()
            def read_pair(cost):
                images = []
                for _ in range(2):
                    reader = PostgresReadModelProvider(postgres_dsn)
                    try:
                        facts, digest, generation, _ = reader.project_runtime_snapshot(project_id="P1", view_key="project_facts", metadata_only=False)
                        assert project_facts_content_hash(facts) == digest
                        view = build_project_view_native(facts, "cost_summary_detail", expected_hash=digest,
                                                          expected_org_id="local", expected_project_id="P1")
                        assert float(view["rows"][0]["values"]["csd_cost"]) == cost
                        images.append((facts, digest, generation, view))
                    finally:
                        reader.close()
                assert images[0] == images[1]
            for field, value in (("remark", "Atomic note"), ("recognized_cost_code", "01-00-0020"), ("split_amount", "35.75")):
                body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=identity,
                    client_mutation_id=uuid.uuid4().hex, expected_revision=revision,
                    payload={"project_id": "P1", "field_key": field, "new_value": value})
                kwargs = dict(user=user, impact=ImpactGraph().resolve("update", "split_row"),
                              operation_id=body.client_mutation_id, diagnostics_id="remaining-scalar-qualification")
                receipt = await repo.commit_mutation(body, **kwargs)
                queued_amount = money and field == "split_amount"
                assert ("committed_delta" in receipt.authoritative) is not queued_amount
                if queued_amount:
                    assert receipt.queued_jobs
                frozen = _scalar_snapshot(postgres_dsn)
                replay = await repo.commit_mutation(body, **kwargs)
                assert replay.model_dump() == receipt.model_dump()
                assert _scalar_snapshot(postgres_dsn) == frozen
                await finish_jobs(repo)
                _admit(postgres_dsn, project="P1")
                await finish_jobs(repo)
                await asyncio.to_thread(read_pair, 35.75 if field == "split_amount" else 60)
                with connect(postgres_dsn) as conn:
                    row = conn.execute("select revision,split_amount,leaf_overrides_json from split_rows where row_id=%s", (identity,)).fetchone()
                revision = row[0]
                assert float(row[1]) == (35.75 if field == "split_amount" else 60)
                overrides = json.loads(row[2]) if isinstance(row[2], str) else row[2]
                if money:
                    assert overrides["__amount_origin_v1"] == ("manual" if field == "split_amount" else "auto")
        finally:
            await repo._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_two_synthetic_http_clients_converge_after_alternating_real_workbook_imports(postgres_dsn, tmp_path):
    """Two HTTP clients and SQLite pending stores; no device, Qt or live-SSE claim."""
    import httpx

    from business_api.change_events import PostgresChangeEventStore
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository
    from costflow.integrations.source_ingestion import transform_artifact_to_flow_rows
    from costflow.services.flow_bundle import read_flow_bundle
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_lark_parent_identity_postgres import finish_jobs
    from tests.test_leaf_flow_projection_jobs import _cost_code_rows
    from tests.test_source_generation_lease_postgres import _refresh_test_admin

    _install_refresh_schema(postgres_dsn)
    with _refresh_test_admin(postgres_dsn) as admin:
        admin.execute("insert into cloud_sessions(session_id,user_id) values('session-b','user-2')")
    # A real Speed export's address parser does not recognize a placeholder
    # such as 'Project One'. Derive fixture authority from its actual output;
    # neither parser output nor uploaded rows are rewritten for the test.
    directory_probe = tmp_path / "synthetic-directory-probe.xlsx"
    _workbook(directory_probe, 100)
    parsed, = transform_artifact_to_flow_rows("speed_lark", str(directory_probe))
    source_project = parsed["sw_project_addr"]
    assert source_project, parsed
    async def prepare_directories():
        from business_api.authority_jobs import recalculate_contract_rollups

        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            async with repo._pool.connection() as conn:
                # Keep the fixture's single authoritative project. Adding
                # unrelated master rows without their desktop publications
                # would make an organization-wide read correctly unavailable.
                await conn.execute("update cloud_project_master set project_name=%s,revision=revision+1 where project_id='project-1'",
                                   (source_project,))
                await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                   "values('local','project-1','yes')")
                for code in _cost_code_rows():
                    await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values('local',%s,%s,%s)",
                                       (code["code"], code["description"], code["level"]))
                async with conn.cursor() as cur:
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                        "project_ids": ["project-1"], "job_type": "recalculate_contract_rollups"})
        finally:
            await repo._pool.close()
    _run_async(prepare_directories())
    app = _app(postgres_dsn, real_sessions=True)
    app.state.read_model_provider = PostgresReadModelProvider(postgres_dsn)
    app.state.change_event_store = PostgresChangeEventStore(postgres_dsn, connection_pool=app.state.repository._pool)
    async def publish():
        repo = PostgresBusinessRepository(postgres_dsn)
        try:
            await finish_jobs(repo)
        finally:
            await repo._pool.close()
    shared_headers = {"X-CostFlow-Flow-Bundle": "flow_bundle.v1", "X-CostFlow-Flow-Root": "flow_bucket_root.v1",
        "X-CostFlow-Flow-Row-Hash": "flow_row_buckets.v1", "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
    with _serve(app) as (http, _), httpx.Client(base_url=str(http.base_url), timeout=20) as peer:
        images_before = None
        for ordinal, amount in enumerate((2000, 10000, 7500)):
            user, session = ("user-1", "session-1") if ordinal % 2 == 0 else ("user-2", "session-b")
            capture = _capture(http, tmp_path, user=user, session=session)
            with _lifecycle(http, capture, tmp_path, amount) as (lifecycle, worker, pending, _):
                lifecycle.preview()
                assert worker.commit_body["rows"][0]["sw_project_addr"] == source_project
                assert lifecycle.confirm()["status"] == "succeeded" and not pending()
            _run_async(publish())
            images = []
            for client, actor, sid in ((http, "user-1", "session-1"), (peer, "user-2", "session-b")):
                headers = HEADERS | shared_headers | {"Authorization": f"Bearer {actor}", "X-CostFlow-Actor-Session-Id": sid}
                with client.stream("GET", "/runtime/snapshots", params={"scope_key": "__org__", "view_key": "flow", "complete_flow": "true"}, headers=headers) as response:
                    assert response.status_code == 200, response.read()
                    image = read_flow_bundle(response.iter_raw())
                assert image["payload"]["rows"]
                assert {float(row["values"]["flow_amount"]) for row in image["payload"]["rows"]} == {float(amount)}
                assert sum(float(row["values"]["split_amount"]) for row in image["payload"]["rows"]) == amount
                images.append((image["revision"], image["content_hash"], image["event_sequence"], image["payload"]["rows"]))
            assert images[0] == images[1]
            if images_before:
                assert images[0][0] > images_before[0] and images[0][1] != images_before[1]
            images_before = images[0]
            with connect(postgres_dsn) as conn:
                assert conn.execute("select amount from source_transactions").fetchone() == (str(amount),)

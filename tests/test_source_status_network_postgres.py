"""Source timestamps reach fresh desktops through real loopback HTTP and SSE."""
import asyncio
import multiprocessing
import socket
import threading
import time
import traceback
import uuid

import httpx
import pytest
import uvicorn

from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def _desktop(connection, url, root):
    from pathlib import Path
    from types import SimpleNamespace

    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication

    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from costflow.views.grid_columns import ViewMode
    from tests.conftest import _silence_dialogs, main_window
    from tests.test_cloud_runtime import _Protector

    root = Path(root)
    root.mkdir(exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    patch = pytest.MonkeyPatch()
    _silence_dialogs.__wrapped__(patch, SimpleNamespace(node=SimpleNamespace(get_closest_marker=lambda _: None)))
    fixture = main_window.__wrapped__(app, root, patch)
    window = next(fixture)
    runtime = None
    timer = QTimer()
    identity = ["source-status-user"]
    seen = [None]
    last_state = [None]
    inspect_cache = [False]
    resets = []
    reset_source = window._v2_reset_source_status
    def reset_status():
        reset_source()
        resets.append(dict(window.source_meta))
        assert window.lbl_payment_refresh_status.text() == "Payment Lark: --"
    patch.setattr(window, "_v2_reset_source_status", reset_status)
    try:
        adapter = HttpxCloudRuntimeAdapter(base_url=url, token_provider=lambda: identity[0],
            session_id_provider=lambda: "source-status-session", client=httpx.Client(trust_env=False),
            sse_client_factory=lambda: httpx.AsyncClient(trust_env=False),
            session_registrar=lambda: SessionReady(identity[0], "source-status-session", True))
        runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(root / "cache.sqlite", protector=_Protector()))
        def configure():
            window._v2_configure_cloud_runtime(runtime, account_id=identity[0], org_id="local",
                project_id="project-1", authorized_project_ids=("project-1",), scope_factory=CloudScope)
            window._v2_view_mode = ViewMode.COST_CODE
            assert window._v2_request_authoritative_view()
        configure()
        window.show()
        def tick():
            try:
                meta = window.__dict__.get("source_meta") or {}
                key = (identity[0], repr(meta))
                listener = window.__dict__.get("_v2_cloud_change_worker")
                diagnostic = (repr(meta), bool(listener and listener.isRunning()), window.__dict__.get("_v2_cloud_snapshot_state_descriptor"), window.lbl_payment_refresh_status.toolTip())
                if diagnostic != last_state[0]:
                    last_state[0] = diagnostic
                    connection.send({"kind": "progress", "state": diagnostic})
                if meta and listener and listener.isRunning() and key != seen[0]:
                    seen[0] = key
                    connection.send({"kind": "status", "account": identity[0], "meta": dict(meta),
                        "label": window.lbl_payment_refresh_status.text(),
                        "tooltip": window.lbl_payment_refresh_status.toolTip(), "sse": True})
                if inspect_cache[0] and window.__dict__.get("_v2_source_status_worker") is None:
                    inspect_cache[0] = False
                    cached = runtime._cache.load_current(CloudScope(identity[0], "local", "__org__", "source_metadata"))
                    connection.send({"kind": "cache", "meta": {r["values"]["source_key"]: r["values"]
                        for r in cached.payload["rows"]}, "authority": [cached.manifest.revision,
                        cached.manifest.content_hash, cached.manifest.event_sequence]})
                if connection.poll():
                    command = connection.recv()
                    if command == "stop":
                        timer.stop()
                        app.exit(0)
                    elif command == "cache":
                        inspect_cache[0] = True
                    elif command in {"relogin", "switch"}:
                        if command == "switch":
                            identity[0] = "source-status-other"
                        reset_count = len(resets)
                        configure()
                        assert len(resets) > reset_count and resets[-1] == {}, "session boundary must clear old labels"
                        seen[0] = None
                        connection.send({"kind": "reset", "account": identity[0]})
            except BaseException:
                connection.send({"kind": "error", "detail": traceback.format_exc()})
                app.exit(1)
        timer.timeout.connect(tick)
        timer.start(20)
        app.exec()
    except BaseException:
        connection.send({"kind": "error", "detail": traceback.format_exc()})
    finally:
        timer.stop()
        window._v2_cancel_cloud_change_listener()
        if runtime:
            runtime.close()
        fixture.close()
        patch.undo()
        connection.close()


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
def test_unchanged_source_import_updates_two_fresh_desktops_via_sse(postgres_dsn, tmp_path, monkeypatch, record_property):
    from business_api.app import create_app
    from business_api.change_events import PostgresChangeEventStore
    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.source_delta import build_source_inventory
    from tests.test_business_api_contracts import FakeSessionChecker, _settings
    from tests.test_ledger_source_readiness_postgres import _start
    from tests.test_projection_replay_postgres import _business_hashes

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    loop = asyncio.SelectorEventLoop()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    state, errors, requests = {}, [], []
    async def initialize():
        repository, _, _, _, row, first, import_rows = await _start(postgres_dsn)
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','peer','Peer Project')")
        peer = {**row, "record_key": "payment:peer", "request_no": "FLOW-PEER",
            "desc_project": "Peer Project", "sw_project_addr": "Peer Project", "amount": "70", "flow_split_amount": "70"}
        first = await import_rows([row, peer], first.revision)
        jobs = await repository.run_queued_compute_jobs(max_jobs=10)
        assert not jobs.failed
        async with repository._pool.connection() as conn:
            heads = await (await conn.execute("select project_id from business_project_financial_heads order by project_id")).fetchall()
            assert {h["project_id"] for h in heads} == {"project-1", "peer"}
        provider, events = PostgresReadModelProvider(postgres_dsn), PostgresChangeEventStore(postgres_dsn)
        class Auth:
            async def user_from_bearer(self, token):
                return UserContext(user_id=token, role="super_admin")
        app = create_app(_settings(), auth_backend=Auth(), repository=repository,
            session_checker=FakeSessionChecker(), read_model_provider=provider, change_event_store=events)
        @app.middleware("http")
        async def observe(request, call_next):
            requests.append(request.url.path)
            return await call_next(request)
        state.update(repository=repository, events=events, rows=[row, peer], first=first,
            server=uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, timeout_graceful_shutdown=5)))
    def serve():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(initialize())
            loop.run_until_complete(state["server"].serve(sockets=[sock]))
        except BaseException:
            errors.append(traceback.format_exc())
        finally:
            for key in ("events", "repository"):
                if key in state:
                    loop.run_until_complete(state[key]._pool.close())
            loop.close()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    processes, connections, seen = [], [], []
    def wait(predicate, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert not errors, errors
            for number, pipe in enumerate(connections):
                while pipe.poll():
                    value = pipe.recv()
                    assert value["kind"] != "error", value.get("detail")
                    seen.append({"client": number, **value})
            if predicate():
                return
            time.sleep(.02)
        pytest.fail(repr({"seen": seen[-6:], "requests": requests}))
    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=15)
    async def financial_state():
        return await _business_hashes(state["repository"], (
            "source_transactions", "split_rows", "business_flow_projection_leaf_rows",
            "business_project_financial_heads", "business_dependency_revisions", "business_compute_jobs"))
    try:
        wait(lambda: state.get("server") and state["server"].started)
        before = run(financial_state())
        from costflow.services.cloud_runtime import (
            CloudScope,
            HttpCloudRuntime,
            HttpxCloudRuntimeAdapter,
            SessionReady,
            VerifiedSnapshotStore,
        )
        from tests.test_cloud_runtime import _Protector
        probe = HttpCloudRuntime(HttpxCloudRuntimeAdapter(base_url=url, token_provider=lambda: "source-status-user",
            session_id_provider=lambda: "source-status-session", client=httpx.Client(trust_env=False),
            sse_client_factory=lambda: httpx.AsyncClient(trust_env=False),
            session_registrar=lambda: SessionReady("source-status-user", "source-status-session", True)),
            cache=VerifiedSnapshotStore(tmp_path / "probe.sqlite", protector=_Protector()))
        try:
            initial = probe.load_authoritative_snapshot(CloudScope("source-status-user", "local", "__org__", "source_metadata"))
            assert initial.payload["rows"]
        finally:
            probe.close()
        ctx = multiprocessing.get_context("spawn")
        for number in range(2):
            parent, child = ctx.Pipe()
            process = ctx.Process(target=_desktop, args=(child, url, str(tmp_path / str(number))))
            process.start()
            child.close()
            processes.append(process)
            connections.append(parent)
        wait(lambda: len({v["client"] for v in seen if v["kind"] == "status"}) == 2)
        original = state["first"].source_meta.updated_at
        assert all(v["meta"]["payment_lark"]["updated_at"] == original for v in seen if v["kind"] == "status")
        inventory = build_source_inventory(state["rows"], source_key="payment_lark",
            base_revision=state["first"].revision, import_mode="snapshot")
        operation = uuid.uuid4().hex
        headers = {"Authorization": "Bearer source-status-user", "X-CostFlow-Client-Version": "2.3.4",
            "X-CostFlow-Actor-Session-Id": "source-status-session", "Idempotency-Key": operation}
        with httpx.Client(base_url=url, headers=headers, trust_env=False) as http:
            checked = http.post("/source/inventory", json=inventory)
            assert checked.status_code == 200, checked.text
            verified = checked.json()
            assert verified["upload_record_keys"] == [] and verified["removed_record_keys"] == []
            response = http.post("/source/delta", json={"source_kind": "source_rows", "source_key": "payment_lark",
                "base_revision": state["first"].revision, "client_import_id": operation,
                "import_mode": "snapshot", "rows": [], "inventory": inventory,
                "inventory_hash": verified["inventory_hash"], "removed_record_keys": []})
            assert response.status_code == 200, response.text
            result = response.json()
            assert not result["business_changed"] and not result["queued_jobs"]
            updated = result["source_meta"]["updated_at"]
            assert updated > original
        wait(lambda: len({v["client"] for v in seen if v["kind"] == "status"
            and v["meta"]["payment_lark"]["updated_at"] == updated}) == 2)
        from datetime import datetime

        expected = datetime.fromtimestamp(updated)
        for displayed in (v for v in seen if v["kind"] == "status" and v["meta"]["payment_lark"]["updated_at"] == updated):
            assert displayed["label"] == f"Payment Lark: {expected:%m-%d %H:%M}"
            assert displayed["tooltip"].splitlines()[0] == f"Payment Lark: {expected:%Y-%m-%d %H:%M:%S}"
            from costflow.services.source_import_outcome import source_timestamp_explanation

            assert source_timestamp_explanation() in displayed["tooltip"]
        for connection in connections:
            connection.send("cache")
        wait(lambda: len([v for v in seen if v["kind"] == "cache"]) == 2)
        assert all(v["meta"]["payment_lark"]["updated_at"] == updated for v in seen if v["kind"] == "cache")
        for command in ("relogin", "switch"):
            start = len(seen)
            connections[0].send(command)
            wait(lambda start=start: any(v["kind"] == "status" and v["client"] == 0
                and v["meta"]["payment_lark"]["updated_at"] == updated for v in seen[start:]))
            assert any(v["kind"] == "reset" for v in seen[start:])
            current = next(v for v in reversed(seen) if v["kind"] == "status" and v["client"] == 0)
            assert current["meta"]["payment_lark"]["updated_at"] == updated
            assert current["label"] != "Payment Lark: --"
        connections[0].send("stop")
        processes[0].join(10)
        assert processes[0].exitcode == 0
        connections[0].close()
        parent, child = ctx.Pipe()
        restarted = ctx.Process(target=_desktop, args=(child, url, str(tmp_path / "0")))
        restarted.start()
        child.close()
        processes[0], connections[0] = restarted, parent
        start = len(seen)
        wait(lambda: any(v["kind"] == "status" and v["client"] == 0
            and v["meta"]["payment_lark"]["updated_at"] == updated for v in seen[start:]))
        assert run(financial_state()) == before
        # A changed amount without source-version evidence is an explicit
        # conflict, delivered to both clients at the retained success timestamp.
        conflicting = [{**state["rows"][0], "amount": "999", "flow_split_amount": "999"}, *state["rows"][1:]]
        inventory = build_source_inventory(conflicting, source_key="payment_lark",
            base_revision=result["revision"], import_mode="snapshot")
        operation = uuid.uuid4().hex
        start = len(seen)
        with httpx.Client(base_url=url, headers={**headers, "Idempotency-Key": operation}, trust_env=False) as http:
            checked = http.post("/source/inventory", json=inventory)
            assert checked.status_code == 200, checked.text
            verified = checked.json()
            response = http.post("/source/delta", json={"source_kind": "source_rows", "source_key": "payment_lark",
                "base_revision": result["revision"], "client_import_id": operation, "import_mode": "snapshot",
                "rows": [row for row in conflicting if row["record_key"] in verified["upload_record_keys"]],
                "inventory": inventory, "inventory_hash": verified["inventory_hash"], "removed_record_keys": []})
            assert response.status_code == 200, response.text
            conflict = response.json()
            assert not conflict["business_changed"] and not conflict["queued_jobs"] and conflict["source_conflicts"]
            assert conflict["source_meta"]["updated_at"] == updated and conflict["source_meta"]["status"] == "conflict"
        wait(lambda: len({v["client"] for v in seen[start:] if v["kind"] == "status"
            and v["meta"]["payment_lark"]["status"] == "conflict"}) == 2)
        for displayed in (v for v in seen[start:] if v["kind"] == "status" and v["meta"]["payment_lark"]["status"] == "conflict"):
            assert displayed["meta"]["payment_lark"]["updated_at"] == updated
            assert " · " in displayed["label"] and " · " in displayed["tooltip"]
        start = len(seen)
        for connection in connections:
            connection.send("cache")
        wait(lambda: len([v for v in seen[start:] if v["kind"] == "cache"]) == 2)
        caches = [v for v in seen[start:] if v["kind"] == "cache"]
        assert all(v["meta"]["payment_lark"]["status"] == "conflict" for v in caches)
        assert caches[0]["authority"] == caches[1]["authority"]
        assert run(financial_state()) == before
        record_property("source_timestamp_terminal", {"clients": 2, "old": original, "updated": updated,
            "fresh_process_restart": True, "financial_state_unchanged": True, "protected_projects": ["project-1", "peer"],
            "conflict_status_converged": True, "conflict_authority": caches[0]["authority"],
            "requests": sorted(set(requests)), "real_auth_provider": False})
    finally:
        for connection, process in zip(connections, processes, strict=False):
            if process.is_alive():
                connection.send("stop")
            process.join(10)
            if process.is_alive():
                process.terminate()
                process.join(5)
            connection.close()
        if state.get("server"):
            state["server"].should_exit = True
        thread.join(10)
        sock.close()
    assert not errors, errors
    assert not thread.is_alive()
    assert all(p.exitcode == 0 for p in processes)

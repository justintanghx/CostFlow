"""Independent Qt processes consuming the normal loopback HTTP/SSE path."""
import asyncio
import hashlib
import json
import multiprocessing
import os
import selectors
import socket
import threading
import time
import traceback
from pathlib import Path

import pytest
import uvicorn

from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def _desktop(connection, base_url, root, name):
    """Use the existing MainWindow fixture; IPC controls user actions only."""
    from decimal import Decimal
    from types import SimpleNamespace

    import httpx
    from openpyxl import Workbook
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QApplication,
        QDialog,
        QFileDialog,
        QInputDialog,
        QLineEdit,
        QMessageBox,
        QPushButton,
    )

    from costflow.services.business_api_client import BusinessApiClient
    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        MutationCommand,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from costflow.services.financial_ledger_adjustments import review_payments
    from costflow.services.i18n import set_language, t
    from costflow.services.scoped_views import Scope
    from costflow.views.financial_ledger_dialog import LedgerMappingDialog
    from costflow.views.grid_columns import ViewMode
    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    from tests.conftest import _silence_dialogs, main_window
    from tests.test_cloud_runtime import _Protector

    root = Path(root)
    root.mkdir()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    patch = pytest.MonkeyPatch()
    _silence_dialogs.__wrapped__(patch, SimpleNamespace(node=SimpleNamespace(get_closest_marker=lambda _name: None)))
    set_language("en")
    fixture = main_window.__wrapped__(app, root, patch)
    window = next(fixture)
    runtime = None
    state, warnings = {"phase": "initial", "seen": None}, []
    timer = QTimer()
    timer.setInterval(20)
    try:
        paths = []
        for number, amount in enumerate((-70, -110)):
            path = root / f"source-{number}.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.title = "Payments"
            sheet.append(["Type", "Date", "Amount", "Payee", "Code", "Flow"])
            sheet.append(["Bank", "2026-09-01", amount, "Acme", "01-01-0010", "FLOW-001"])
            book.save(path)
            book.close()
            paths.append(path)
        source_bytes = [p.read_bytes() for p in paths]
        selected_file = [paths[0]]
        patch.setattr(QFileDialog, "getOpenFileName", lambda *_a: (str(selected_file[0]), ""))
        def mapping(dialog):
            dialog.header.setValue(1)
            dialog.start.setValue(2)
            dialog.end.setValue(2)
            for field, column in {"ledger_type": 1, "payment_date": 2, "raw_amount": 3, "payee": 4, "raw_cost_code": 5, "flow_no": 6}.items():
                dialog.columns[field].setCurrentIndex(dialog.columns[field].findData(column))
            assert dialog._add_mapping()
            return QDialog.DialogCode.Accepted
        patch.setattr(LedgerMappingDialog, "exec", mapping)
        patch.setattr(QMessageBox, "warning", lambda *_a: warnings.append(str(_a[-1])))
        patch.setattr(SourceImportPreviewDialog, "warning", lambda *_a: warnings.append(str(_a[-1])))
        patch.setattr(SourceImportPreviewDialog, "question", lambda *_a: QMessageBox.StandardButton.Yes)
        api = BusinessApiClient(base_url=base_url, token_provider=lambda: "ledger-owner",
            actor_session_id_provider=lambda: name, version_provider=lambda: "2.3.2")
        patch.setattr("costflow.services.business_api_client.build_business_api_client_from_cloud", lambda *_a: api)
        patch.setattr("costflow.services.business_api_read_models.build_business_api_client_from_cloud", lambda *_a: api)
        window.session = SimpleNamespace(user_id="ledger-owner")
        assert window._current_user_id() == "ledger-owner"
        window._costflow_cloud = SimpleNamespace(session_id=lambda: name, is_configured=True, is_logged_in=True)
        adapter = HttpxCloudRuntimeAdapter(base_url=base_url, token_provider=lambda: "ledger-owner",
            session_id_provider=lambda: name, session_registrar=lambda: SessionReady("ledger-owner", name, True),
            client=httpx.Client(trust_env=False),
            sse_client_factory=lambda: httpx.AsyncClient(trust_env=False))
        runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(root / "cache.sqlite", protector=_Protector()))
        window._v2_configure_cloud_runtime(runtime, account_id="ledger-owner", org_id="local", project_id="project-1",
            authorized_project_ids=("project-1", "peer"), scope_factory=CloudScope, mutation_factory=MutationCommand)
        window._v2_view_mode = ViewMode.COST_CODE
        window._v2_flow_group_by_cost_code = False
        window.show()
        window._v2_update_financial_ledger_buttons()
        window._v2_prefetch_business_permissions(("project-1", "peer"))
        window._v2_request_navigation_project_catalog()
        window._v2_undo_stack.request_refresh()
        assert window._v2_request_authoritative_view()
        def send(kind, **values):
            connection.send({"kind": kind, "pid": os.getpid(), "client": name, **values})
        def tick():
            try:
                if warnings:
                    raise AssertionError(warnings)
                snap = window.__dict__.get("_v2_cloud_snapshot")
                if (snap is not None and snap.state in {"ready", "verified_empty"} and window._v2_cloud_loading_scope is None
                        and window.__dict__.get("_v2_permission_snapshot_state") == "ready"):
                    key = (str(snap.revision), snap.content_hash, snap.event_sequence)
                    if key != state["seen"]:
                        state["seen"] = key
                        values = {r.row_id: dict(r.raw_cells or {}) for r in window._v2_dyn_grid.grid_model().rows()}
                        send("snapshot", revision=str(snap.revision), content_hash=snap.content_hash,
                            event_sequence=snap.event_sequence, grid_hash=hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest(),
                            row_count=len(values),
                            components=(snap.presentation.get("metadata") or {}).get("component_revisions", {}),
                            sse_running=bool(window._v2_cloud_change_worker and window._v2_cloud_change_worker.isRunning()))
                if connection.poll():
                    command = connection.recv()
                    if command == "stop":
                        timer.stop()
                        app.exit(0)
                        return
                    if command == "account":
                        state["phase"] = "importing"
                        window._v2_top_toolbar.btn_ledger_import.click()
                    elif command in {"flow_edit", "flow_delete"}:
                        state["flow_action"] = command
                        state["previous_dialog"] = window.__dict__.get("_v2_financial_ledger_dialog")
                        state["phase"] = "reopening_flow"
                        window._v2_top_toolbar.btn_ledger_reopen.click()
                    elif command == "reimport":
                        state["phase"] = "reimporting"
                        selected_file[0] = paths[1]
                        state["previous_dialog"] = window.__dict__.get("_v2_financial_ledger_dialog")
                        window._v2_top_toolbar.btn_ledger_import.click()
                dialog = window.__dict__.get("_v2_financial_ledger_dialog")
                worker = window.__dict__.get("_v2_financial_ledger_worker")
                if state["phase"] == "accounting":
                    saved = window._v2_financial_ledger_store().load(org_id="local", user_id="ledger-owner", project_id="project-1") or {}
                    detail = (saved.get("phase"), bool(worker), bool(dialog), saved.get("published_revision"),
                        saved.get("published_event_sequence"), bool(saved.get("accounting_command")))
                    if detail != state.get("detail"):
                        send("progress", detail=detail, identity=window._v2_financial_ledger_identity())
                        state["detail"] = detail
                if state["phase"] == "flow_return":
                    detail = (str(window._v2_view_mode), bool(worker), bool(dialog), dialog is state.get("previous_dialog"), repr(window.__dict__.get("_v2_ledger_flow_return")))
                    if detail != state.get("flow_detail"):
                        send("flow_progress", detail=detail)
                        state["flow_detail"] = detail
                if state["phase"] == "flow_editor":
                    editors = [e for e in window._v2_dyn_grid.findChildren(QLineEdit) if e.isVisible()]
                    if editors:
                        editor = editors[0]
                        if not state.get("edit_cancelled"):
                            editor.setText("999")
                            QTest.keyClick(editor, Qt.Key.Key_Escape)
                            state["edit_cancelled"] = True
                            assert window._v2_cloud_mutation_worker is None
                            assert Decimal(str(window._v2_cloud_row_payload(state["leaf"])["split_amount"])) == Decimal(str(state["before_amount"]))
                            window._v2_dyn_grid.edit(window._v2_dyn_grid.currentIndex())
                        else:
                            editor.setText("90")
                            state["phase"] = "flow_return"
                            QTest.keyClick(editor, Qt.Key.Key_Return)
                    return
                if state["phase"] == "delete_cancelled" and window._v2_view_mode == ViewMode.FLOW and window._v2_cloud_loading_scope is None:
                    assert window._v2_cloud_mutation_worker is None
                    assert Decimal(str(window._v2_cloud_row_payload(state["leaf"])["split_amount"])) == Decimal(str(state["before_amount"]))
                    send("delete_cancelled", leaf=state["leaf"])
                    state["phase"] = "delete_reopen"
                    window._nav_apply_scoped(Scope("project_id", "project-1"), "cost_code")
                    return
                if state["phase"] == "delete_reopen" and window._v2_view_mode == ViewMode.COST_CODE and window._v2_cloud_loading_scope is None:
                    state["phase"] = "reopening_flow"
                    state["delete_confirm"] = True
                    window._v2_top_toolbar.btn_ledger_reopen.click()
                    return
                if worker is not None or dialog is None:
                    return
                if state["phase"] == "reopening_flow" and dialog is not state["previous_dialog"]:
                    assert dialog.draft["complete"]
                    rows = {r["row_id"]: r for r in dialog.draft["candidate_rows"]}
                    index = next(i for i, row in enumerate(dialog.right_model.rows) if rows[row["leaf_id"]]["recognized_project_id"] == "project-1")
                    state["leaf"] = dialog.right_model.rows[index]["leaf_id"]
                    state["before_amount"] = rows[state["leaf"]]["split_amount"]
                    dialog.right.selectRow(index)
                    state["previous_dialog"] = dialog
                    if state["flow_action"] == "flow_edit":
                        state["phase"] = "flow_editor"
                        dialog.edit_flow.click()
                    else:
                        confirm = state.get("delete_confirm", False)
                        patch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes if confirm else QMessageBox.StandardButton.Cancel)
                        state["phase"] = "flow_return" if confirm else "delete_cancelled"
                        dialog.delete_flow.click()
                    return
                if state["phase"] == "flow_return" and window._v2_view_mode == ViewMode.COST_CODE and dialog is not state["previous_dialog"]:
                    rows = {r["row_id"]: r for r in dialog.draft["candidate_rows"]}
                    if state["flow_action"] == "flow_edit":
                        assert Decimal(str(rows[state["leaf"]]["split_amount"])) == Decimal("90"), rows[state["leaf"]]
                        assert dialog.match_decisions[0]["status"] == "needs_review"
                        send("flow_edited", leaf=state["leaf"], event_sequence=window._v2_cloud_snapshot.event_sequence)
                    else:
                        assert state["leaf"] not in rows
                        send("flow_deleted", leaf=state["leaf"], event_sequence=window._v2_cloud_snapshot.event_sequence)
                    state["phase"] = "idle"
                    return
                if state["phase"] == "importing":
                    dialog.currency_confirm.setChecked(True)
                    patch.setattr(QInputDialog, "getItem", lambda *_a, **_k: (t("ledger.field.raw_amount"), True))
                    patch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("-80", True))
                    dialog.payment_correct.click()
                    assert dialog.draft["lines"][0]["raw_amount"] == "-70.00"
                    state["previous_dialog"] = dialog
                    state["phase"] = "refreshing"
                    window._v2_top_toolbar.btn_ledger_reopen.click()
                elif state["phase"] == "refreshing" and dialog is not state["previous_dialog"]:
                    dialog.currency_confirm.setChecked(True)
                    dialog.editor_box.setChecked(True)
                    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
                    candidates = {r["row_id"]: r for r in dialog.draft["candidate_rows"]}
                    local = next(i for i, row in enumerate(dialog.right_model.rows) if candidates[row["leaf_id"]]["recognized_project_id"] == "project-1")
                    dialog.right.selectRow(local)
                    editor = dialog.decision_editor
                    editor.load_leaves()
                    editor.basis.setCurrentIndex(editor.basis.findData("ledger"))
                    assert editor.allocations.rowCount() == 1
                    editor.allocations.item(0, 1).setText("80")
                    editor.buttons["confirm"].click()
                    assert not warnings and dialog.next_button.isEnabled(), dialog.summary.text()
                    assert len(dialog.match_decisions) == 1 and not editor.dirty
                    state["phase"] = "accounting"
                    dialog.next_button.click()
                elif state["phase"] == "accounting":
                    saved = window._v2_financial_ledger_store().load(org_id="local", user_id="ledger-owner", project_id="project-1")
                    if saved and saved.get("phase") == "saved":
                        assert saved["published_original_lines"][0]["raw_amount"] == "-70.00"
                        assert saved["published_lines"][0]["raw_amount"] == "-80"
                        send("accounted", ledger_revision=saved["published_revision"], event_sequence=saved["displayed_event_sequence"])
                        state["phase"] = "idle"
                elif state["phase"] == "reimporting" and dialog is not state["previous_dialog"]:
                    dialog.left.setCurrentIndex(dialog.left_model.index(0, 0))
                    old_id = dialog.previous[0].line_id
                    dialog.prior.setCurrentIndex(dialog.prior.findData(old_id))
                    button = next(b for b in dialog.findChildren(QPushButton) if b.text() == t("ledger.confirm_prior"))
                    button.click()
                    review = review_payments(dialog.current_draft())
                    assert old_id in review.conflicts and not dialog.next_button.isEnabled()
                    assert review.merged.effective[0].raw_amount == "-80"
                    assert dialog.draft["lines"][0]["raw_amount"] == "-110.00"
                    dialog.save_button.click()
                    dialog.close()
                    state["previous_dialog"] = dialog
                    state["phase"] = "reopening_conflict"
                    window._v2_top_toolbar.btn_ledger_reopen.click()
                elif state["phase"] == "reopening_conflict" and dialog is not state["previous_dialog"]:
                    assert review_payments(dialog.current_draft()).conflicts
                    assert [p.read_bytes() for p in paths] == source_bytes
                    send("conflict_saved", conflicts=review_payments(dialog.current_draft()).conflicts)
                    state["phase"] = "idle"
            except BaseException:
                send("error", detail=traceback.format_exc(), phase=state["phase"])
                timer.stop()
                app.exit(1)
        timer.timeout.connect(tick)
        timer.start()
        QTimer.singleShot(120000, lambda: (send("error", detail="client watchdog expired"), app.exit(2)))
        app.exec()
    except BaseException:
        connection.send({"kind": "error", "client": name, "detail": traceback.format_exc()})
    finally:
        timer.stop()
        window._v2_cancel_cloud_change_listener()
        if runtime is not None:
            runtime.close()
        fixture.close()
        patch.undo()
        connection.close()


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_two_independent_qt_clients_account_and_receive_real_sse_then_preserve_reimport_conflict(postgres_dsn, tmp_path, monkeypatch, record_property):
    from business_api.app import create_app
    from business_api.change_events import PostgresChangeEventStore
    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from tests.test_business_api_contracts import FakeSessionChecker, _settings
    from tests.test_ledger_source_readiness_postgres import _start
    from tests.test_master_edit_history_postgres import _commit

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    state, errors, requests = {}, [], []
    stop_worker = threading.Event()
    async def initialize():
        repository, _app, _headers, _request, row, first, import_rows = await _start(postgres_dsn)
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','peer','Peer Project')")
        shared = {**row, "raw_json": {"__lark_source_times": {"updated_at": "2026-09-02T00:00:00Z"}},
                  "flow_split_amount": "60 | 40", "sw_project_addr": "16970 Cypress Way | Peer Project",
            "desc_project": "16970 Cypress Way | Peer Project", "sw_cost_code": "01-01-0010 | 01-01-0010"}
        await import_rows([shared], first.revision)
        jobs = await repository.run_queued_compute_jobs(max_jobs=10)
        assert not jobs.failed
        async with repository._pool.connection() as conn:
            foreign = await (await conn.execute("select * from business_flow_projection_leaf_rows where is_leaf and recognized_project_id='peer'")).fetchone()
        await _commit(repository, UserContext(user_id="ledger-owner", role="super_admin"), "split_row", foreign["row_id"],
            operation="update", revision=foreign["output_revision"], payload={"project_id": "peer", "field_key": "remark", "new_value": "protected peer note"})
        jobs = await repository.run_queued_compute_jobs(max_jobs=10)
        assert not jobs.failed
        provider, events = PostgresReadModelProvider(postgres_dsn), PostgresChangeEventStore(postgres_dsn)
        class Auth:
            async def user_from_bearer(self, _token):
                return UserContext(user_id="ledger-owner", role="super_admin")
        app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=FakeSessionChecker(),
            read_model_provider=provider, change_event_store=events)
        @app.middleware("http")
        async def observe(request, call_next):
            requests.append(request.url.path)
            return await call_next(request)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, timeout_graceful_shutdown=5))
        state.update(repository=repository, provider=provider, events=events, server=server)
    async def work():
        while not stop_worker.is_set():
            result = await state["repository"].run_queued_compute_jobs(max_jobs=1)
            assert not result.failed, result.model_dump()
            await asyncio.sleep(0.01)
    def serve():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(initialize())
            worker = loop.create_task(work())
            loop.run_until_complete(state["server"].serve(sockets=[sock]))
            stop_worker.set()
            loop.run_until_complete(worker)
        except BaseException:
            errors.append(traceback.format_exc())
        finally:
            for key in ("events", "repository"):
                if key in state:
                    loop.run_until_complete(state[key]._pool.close())
            loop.close()
    thread = threading.Thread(target=serve, name="ledger-network-server", daemon=True)
    thread.start()
    processes, connections, seen = [], [], []
    def read_until(predicate, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert not errors, errors
            for connection in connections:
                while connection.poll():
                    value = connection.recv()
                    seen.append(value)
                    assert value["kind"] != "error", value.get("phase", "") + "\n" + value.get("detail", "")
            if predicate():
                return
            time.sleep(0.02)
        pytest.fail("Network terminal not reached: " + repr(seen[-4:]))
    def run(coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout=15)
    async def protected():
        async with state["repository"]._pool.connection() as conn:
            raw = await (await conn.execute("select * from source_transactions order by record_key")).fetchall()
            peer = await (await conn.execute("select * from split_rows where recognized_project_id='peer' order by row_id")).fetchall()
            return raw, peer
    try:
        read_until(lambda: state.get("server") and state["server"].started)
        before = run(protected())
        ctx = multiprocessing.get_context("spawn")
        for name in ("client-a", "client-b"):
            parent, child = ctx.Pipe()
            process = ctx.Process(target=_desktop, args=(child, url, str(tmp_path / name), name))
            process.start()
            child.close()
            connections.append(parent)
            processes.append(process)
        read_until(lambda: len({v["client"] for v in seen if v["kind"] == "snapshot"}) == 2)
        assert len({p.pid for p in processes}) == 2 and all(p.pid != os.getpid() for p in processes)
        assert all(v["sse_running"] for v in seen if v["kind"] == "snapshot")
        connections[0].send("account")
        read_until(lambda: any(v["kind"] == "accounted" for v in seen))
        read_until(lambda: len({v["client"] for v in seen if v["kind"] == "snapshot" and v["components"].get("financial_ledger") == 1}) == 2)
        final = {v["client"]: v for v in seen if v["kind"] == "snapshot" and v["components"].get("financial_ledger") == 1}
        for key in ("revision", "content_hash", "event_sequence", "grid_hash", "row_count", "components"):
            assert final["client-a"][key] == final["client-b"][key], key
        assert run(protected()) == before
        connections[0].send("flow_edit")
        read_until(lambda: any(v["kind"] == "flow_edited" for v in seen))
        edit_event = next(v["event_sequence"] for v in seen if v["kind"] == "flow_edited")
        read_until(lambda: any(v["kind"] == "snapshot" and v["client"] == "client-b" and v["event_sequence"] >= edit_event for v in seen))
        assert run(protected()) == before
        connections[0].send("reimport")
        read_until(lambda: any(v["kind"] == "conflict_saved" for v in seen))
        async def ledger_revision():
            async with state["repository"]._pool.connection() as conn:
                return (await (await conn.execute("select revision from business_financial_ledgers where project_id='project-1'")).fetchone())["revision"]
        assert run(ledger_revision()) == 1 and run(protected()) == before
        connections[0].send("flow_delete")
        read_until(lambda: any(v["kind"] == "flow_deleted" for v in seen))
        assert any(v["kind"] == "delete_cancelled" for v in seen)
        delete_event = next(v["event_sequence"] for v in seen if v["kind"] == "flow_deleted")
        read_until(lambda: any(v["kind"] == "snapshot" and v["client"] == "client-b" and v["event_sequence"] >= delete_event for v in seen))
        end = {v["client"]: v for v in seen if v["kind"] == "snapshot" and v["components"].get("financial_ledger") == 1 and v["event_sequence"] >= delete_event}
        assert set(end) == {"client-a", "client-b"}
        for field in ("revision", "content_hash", "event_sequence", "grid_hash", "row_count", "components"):
            assert end["client-a"][field] == end["client-b"][field], field
        assert run(protected()) == before and run(ledger_revision()) == 1
        assert any("events" in path for path in requests), requests
        record_property("clients", json.dumps({k: {field: v[field] for field in ("pid", "revision", "content_hash", "event_sequence")} for k, v in final.items()}))
        record_property("transport", "two independent Qt processes and caches; actual loopback HTTP/SSE; ordinary compute worker")
    finally:
        (tmp_path / "network-events.json").write_text(json.dumps(seen, default=str, indent=2), encoding="utf-8")
        for connection, process in zip(connections, processes, strict=True):
            if process.is_alive():
                try:
                    connection.send("stop")
                except (BrokenPipeError, OSError):
                    pass
        cleanup_deadline = time.monotonic() + 10
        while any(process.is_alive() for process in processes) and time.monotonic() < cleanup_deadline:
            for connection in connections:
                try:
                    while connection.poll():
                        connection.recv()
                except (EOFError, OSError):
                    pass
            time.sleep(0.02)
        for connection, process in zip(connections, processes, strict=True):
            process.join(0)
            if process.is_alive():
                process.terminate()
                process.join(5)
            connection.close()
        stop_worker.set()
        if "server" in state:
            state["server"].should_exit = True
        thread.join(12)
        sock.close()
        if "provider" in state:
            state["provider"].close()
        assert not thread.is_alive() and not errors, errors
        assert all(p.exitcode == 0 for p in processes), [(p.pid, p.exitcode) for p in processes]

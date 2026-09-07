"""Real Qt close entry keeps workers alive and only closes the chosen workspace."""

import threading
from types import SimpleNamespace

import pytest
from PyQt6.QtGui import QCloseEvent

pytestmark = pytest.mark.gate_b


def test_close_waits_for_supplier_preview_worker_parented_to_window(main_window, qapp):
    from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker

    started, release = threading.Event(), threading.Event()

    def ready():
        started.set()
        release.wait(5)
        return SimpleNamespace(active=True, user_id="test", session_id="session")

    worker = CloudScopeBundleWorker(runtime=SimpleNamespace(ensure_session_ready=ready), scopes=(),
                                   generation=1, request_identity=(), parent=main_window)
    # This is the actual supplier preview's ownership; it is not in _v2_cloud_workers.
    main_window._v2_supplier_recode_worker = worker
    worker.start()
    try:
        assert started.wait(2)
        event = QCloseEvent()
        main_window.closeEvent(event)
        assert not event.isAccepted(), "Qt must not destroy the live supplier preview QThread"
        assert worker in main_window._v2_close_pending_workers
    finally:
        release.set()
        assert worker.wait(3000)
        qapp.processEvents()


def test_rejected_startup_uses_close_coordinator_before_return(main_window, qapp, monkeypatch):
    from PyQt6.QtCore import QTimer

    from costflow.app import main_window as entry
    from costflow.services import error_guard, single_instance
    from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker

    started, release = threading.Event(), threading.Event()

    def ready():
        started.set()
        release.wait(5)
        return SimpleNamespace(active=True, user_id="test", session_id="session")

    worker = CloudScopeBundleWorker(runtime=SimpleNamespace(ensure_session_ready=ready), scopes=(),
                                   generation=1, request_identity=(), parent=main_window)
    main_window._v2_supplier_recode_worker = worker
    main_window._v2_cloud_runtime = SimpleNamespace(close=release.set)
    monkeypatch.setattr(entry, "MainWindow", lambda: main_window)
    monkeypatch.setattr(entry, "_write_boot_log", lambda: None)
    monkeypatch.setattr(entry, "_close_splash", lambda: None)
    monkeypatch.setattr(error_guard, "install_global_exception_guard", lambda *_args: None)
    monkeypatch.setattr(error_guard, "install_crash_forensics", lambda *_args: None)
    monkeypatch.setattr(error_guard, "build_safe_application_class", lambda _base: lambda _args: qapp)
    monkeypatch.setattr(single_instance, "take_preacquired_guard", lambda: object())

    def rejected(_window):
        worker.start()
        assert started.wait(2)
        return False

    monkeypatch.setattr(entry, "_run_startup_login_gate", rejected)
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(qapp.quit)
    watchdog.start(3000)  # Bound a regression without destroying a live thread.
    try:
        entry.main()
        assert release.is_set(), "Startup rejection must close its already-attached transport"
        assert not worker.isRunning(), "Startup must not return with a live QThread"
    finally:
        watchdog.stop()
        release.set()
        assert worker.wait(3000)


def test_detached_close_hides_only_child_while_its_request_finishes(loaded_window, qapp):
    from costflow.services.cloud_runtime import MutationCommand
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_view_authority import (
        _BlockingMutationRuntime,
        _editable_flow_envelope,
        _Scope,
        _wait_until,
    )

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingMutationRuntime({"flow": _editable_flow_envelope(scope)})
    transport_closed = []
    runtime.close = lambda: transport_closed.append(True)
    owner = loaded_window
    owner._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                     authorized_project_ids=("project",), scope_factory=_Scope,
                                     mutation_factory=MutationCommand)
    owner._v2_view_mode = ViewMode.FLOW
    owner._v2_request_authoritative_view()
    owner.show()
    assert _wait_until(qapp, lambda: owner._v2_cloud_snapshot is not None)
    owner._v2_top_toolbar.btn_open_independent.click()
    child = owner._v2_independent_views[0]
    assert child._v2_submit_authoritative_cell_edit("flow-1", "project_name", "Old", "New")
    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    try:
        child.close()
        qapp.processEvents()
        assert not child.isVisible(), "Closed child must not display a session-ended surface while waiting"
        assert owner.isVisible() and owner._v2_cloud_snapshot is not None
        assert not owner.__dict__.get("_v2_cloud_session_loss_applied")
        assert not transport_closed
        assert child in owner._v2_independent_views  # Retain the live QThread owner.
    finally:
        runtime.release_first_mutation.set()
        assert _wait_until(qapp, lambda: not owner._v2_independent_views)


def test_loading_process_exits_and_releases_its_real_single_instance_lock(tmp_path):
    import os
    import subprocess
    import sys
    import textwrap
    import uuid
    from pathlib import Path

    from costflow.services.single_instance import SingleInstanceGuard

    app_id = "CostFlow.LifecycleTest." + uuid.uuid4().hex
    script = textwrap.dedent(r'''
        import os, sys, threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication
        import costflow.paths as paths
        paths._PACKAGE_PARENT = sys.argv[2]
        os.chdir(sys.argv[2])
        from costflow.app.main_window import MainWindow
        from costflow.services.single_instance import SingleInstanceGuard
        from costflow.services.cloud_runtime import HttpCloudRuntime, HttpxCloudRuntimeAdapter, SessionReady
        from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker
        from types import SimpleNamespace
        app = QApplication([])
        guard = SingleInstanceGuard(sys.argv[1])
        assert guard.try_acquire()
        app._costflow_single_instance = guard
        accepted, release = threading.Event(), threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                accepted.set()
                release.wait(15)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{}')
                except OSError:
                    pass
            def log_message(self, *_args): pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        adapter = HttpxCloudRuntimeAdapter(
            base_url='http://127.0.0.1:' + str(server.server_address[1]),
            token_provider=lambda: 'test-token', session_id_provider=lambda: 'test-session',
            session_registrar=lambda: SessionReady('test-user', 'test-session', True), timeout_seconds=30)
        runtime = HttpCloudRuntime(adapter)
        window = MainWindow()
        window._v2_close_confirmation_granted = True
        window._v2_cloud_runtime = runtime
        state = SimpleNamespace(load=lambda *_args, **_kwargs: adapter._request('GET', '/blocked'), cancel=lambda: None)
        worker = CloudSnapshotWorker(state=state, runtime=runtime, scope=SimpleNamespace(view_key='flow'), generation=1, parent=window)
        window._v2_cloud_workers = [worker]
        window.show()
        worker.start()
        poll = QTimer()
        def close_when_loading():
            if accepted.is_set():
                poll.stop()
                window.close()
        poll.timeout.connect(close_when_loading)
        poll.start(25)
        QTimer.singleShot(12000, lambda: os._exit(7))
        result = app.exec()
        assert accepted.is_set() and not worker.isRunning()
        release.set()
        server.shutdown()
        server.server_close()
        guard.release()
        print('LOADING_PROCESS_CLOSED')
        sys.exit(result)
    ''')
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    env.pop("COSTFLOW_ALLOW_MULTI_INSTANCE", None)
    result = subprocess.run([sys.executable, "-c", script, app_id, str(tmp_path)], env=env,
                            capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert "LOADING_PROCESS_CLOSED" in result.stdout
    assert "QThread: Destroyed" not in result.stderr
    reopened = SingleInstanceGuard(app_id)
    try:
        assert reopened.try_acquire(), "The closed process must not block relaunch"
    finally:
        reopened.release()


def test_detached_close_preserves_shared_real_http_session_and_owner_listener(loaded_window, qapp):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SessionReady
    from costflow.views.grid_columns import ViewMode
    from tests.test_cloud_view_authority import _editable_flow_envelope, _Scope, _wait_until
    from tests.test_independent_views import Runtime

    release = threading.Event()
    streams = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            is_stream = self.path.startswith("/events")
            self.send_header("Content-Type", "text/event-stream" if is_stream else "application/json")
            self.end_headers()
            if not is_stream:
                self.wfile.write(b'{"active":true}')
                return
            streams.append(True)
            try:
                while not release.wait(0.05):
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            except OSError:
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    adapter = HttpxCloudRuntimeAdapter(base_url=f"http://127.0.0.1:{server.server_address[1]}",
        token_provider=lambda: "test-token", session_id_provider=lambda: "test-session",
        session_registrar=lambda: SessionReady("acct", "test-session", True))
    scope = _Scope("acct", "org", "project", "flow")
    runtime = Runtime({"flow": _editable_flow_envelope(scope)})
    runtime.subscribe_scope_changes = adapter.stream_scope_changes
    owner = loaded_window
    owner._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                    authorized_project_ids=("project",), scope_factory=_Scope)
    owner._v2_view_mode = ViewMode.FLOW
    owner.show()
    owner._v2_request_authoritative_view()
    try:
        assert _wait_until(qapp, lambda: owner._v2_cloud_snapshot is not None and len(streams) == 1)
        owner_listener = owner._v2_cloud_change_worker
        owner._v2_top_toolbar.btn_open_independent.click()
        child = owner._v2_independent_views[0]
        assert _wait_until(qapp, lambda: len(streams) == 2)
        child.close()
        assert not child.isVisible() and owner.isVisible()
        assert _wait_until(qapp, lambda: not owner._v2_independent_views)
        assert runtime.closed == 0
        assert owner_listener.isRunning() and not owner_listener._cancelled.is_set()
        assert owner._v2_cloud_snapshot is not None
        assert adapter._request("GET", "/session/readiness") == {"active": True}
    finally:
        release.set()
        owner.close()
        adapter.close()
        assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in owner._v2_close_pending_workers))
        server.shutdown()
        server.server_close()

"""Real Qt close entry keeps workers alive and only closes the chosen workspace."""

import sys
import threading
from types import SimpleNamespace

import pytest
from PyQt6.QtGui import QCloseEvent

pytestmark = pytest.mark.gate_b


def test_session_ended_notice_closes_without_second_confirmation(main_window, qapp, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views import close_confirmation
    from tests.test_cloud_view_authority import _wait_until

    notices = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: notices.append(args))
    monkeypatch.setattr(close_confirmation, "confirm_application_close",
        lambda *_: pytest.fail("session-ended close must not ask a second question"))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    main_window._v2_pending_session_loss = {"reason_code": "session_revoked", "diagnostics_id": "test"}
    main_window._v2_flush_presence_warning()
    assert len(notices) == 1
    assert main_window._v2_close_confirmation_granted
    assert _wait_until(qapp, lambda: not main_window.isVisible())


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
    assert _wait_until(qapp, lambda: child.isVisible()
        and child._v2_cloud_snapshot is not None
        and child._v2_cloud_snapshot is owner._v2_cloud_snapshot
        and child._v2_cloud_snapshot.scope == scope
        and child.__dict__.get("_v2_cloud_loading_scope") is None, timeout=3.0)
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


@pytest.mark.parametrize("outcome", ["success", "cancelled", "failed"])
def test_ramp_refresh_closes_owned_contexts_before_stopping_driver(qapp, tmp_path, monkeypatch, outcome):
    from contextlib import contextmanager

    from costflow.integrations import ramp_refresh
    from costflow.integrations.lark_refresh import SourceRefreshCancelled

    events = []
    worker = ramp_refresh.RampDataRefreshWorker(str(tmp_path), defer_import=True)

    class BrowserContext:
        def __init__(self, name):
            self.name = name

        def close(self):
            events.append(self.name)

    @contextmanager
    def driver():
        try:
            yield object()
        finally:
            events.append("driver_exit")

    def trigger(_driver):
        worker.ramp_context = BrowserContext("ramp_close")
        worker.lark_link_context = BrowserContext("lark_close")
        if outcome == "cancelled":
            raise SourceRefreshCancelled("cancelled while waiting for login")
        if outcome == "failed":
            raise RuntimeError("browser operation failed")
        return 0

    monkeypatch.setattr(ramp_refresh, "sync_playwright", driver)
    monkeypatch.setattr(worker, "trigger_ramp_export", trigger)
    monkeypatch.setattr(worker, "poll_ramp_download_link", lambda *_: "test-link")
    monkeypatch.setattr(worker, "download_ramp_file", lambda *_: str(tmp_path / "download.zip"))
    worker.run()

    assert events == ["lark_close", "ramp_close", "driver_exit"]
    assert worker.ramp_context is None and worker.lark_link_context is None


@pytest.mark.parametrize("loading_mode", [
    "owner",
    "independent",
    pytest.param("ramp_login", marks=pytest.mark.skipif(
        sys.platform != "win32", reason="Windows browser and native mutex lifecycle terminal")),
])
def test_loading_process_exits_and_releases_its_real_single_instance_lock(tmp_path, loading_mode):
    import os
    import subprocess
    import sys
    import textwrap
    import uuid
    from pathlib import Path

    from costflow.services.single_instance import SingleInstanceGuard

    app_id = "CostFlow.LifecycleTest." + uuid.uuid4().hex
    script = textwrap.dedent(r'''
        import contextlib, faulthandler, os, sys, threading, time
        faulthandler.enable()
        started_at = time.monotonic()
        phase_state = {'current': 'child_started'}
        def phase(name, **details):
            phase_state['current'] = name
            fields = ' '.join(f'{key}={value}' for key, value in sorted(details.items()))
            print(f'LIFECYCLE {time.monotonic() - started_at:.3f}s {name} {fields}', flush=True)
        phase('child_started', mode=sys.argv[3])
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
        phase('imports_ready')
        app = QApplication([])
        guard = SingleInstanceGuard(sys.argv[1])
        assert guard.try_acquire()
        phase('mutex_acquired')
        app._costflow_single_instance = guard
        accepted, release = threading.Event(), threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                phase('http_request_accepted')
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
        phase('window_construct_begin')
        window = MainWindow()
        phase('window_construct_ready')
        window._v2_close_confirmation_granted = True
        window._v2_cloud_runtime = runtime
        loading_window = window
        if sys.argv[3] == 'independent':
            from costflow.app.controllers.independent_views import BorrowedRuntime
            from costflow.views.independent_view_window import IndependentViewWindow
            loading_window = IndependentViewWindow(window)
            loading_window._v2_cloud_runtime = BorrowedRuntime(runtime)
            window._v2_independent_views = [loading_window]
            loading_window.show()
        state = SimpleNamespace(load=lambda *_args, **_kwargs: adapter._request('GET', '/blocked'), cancel=lambda: None)
        worker = CloudSnapshotWorker(state=state, runtime=runtime, scope=SimpleNamespace(view_key='flow'), generation=1, parent=loading_window)
        loading_window._v2_cloud_workers = [worker]
        if sys.argv[3] == 'ramp_login':
            from costflow.integrations.ramp_refresh import RampDataRefreshWorker
            import costflow.integrations.ramp_refresh as ramp_module
            from costflow.services.browser_runtime import launch_persistent
            actual_playwright = ramp_module.sync_playwright
            @contextlib.contextmanager
            def observed_playwright():
                phase('playwright_enter_begin')
                with actual_playwright() as driver:
                    phase('playwright_enter_ready')
                    yield driver
                phase('playwright_exit_ready')
            ramp_module.sync_playwright = observed_playwright
            worker = RampDataRefreshWorker(sys.argv[2], defer_import=True)
            window._v2_cloud_workers = []
            window.source_refresh_workers = {'ramp': worker}
            def launch(playwright, **kwargs):
                phase('browser_launch_begin')
                kwargs['headless'] = True
                context = launch_persistent(playwright, **kwargs)
                phase('browser_launch_ready')
                context.route('**/*', lambda route: route.fulfill(
                    status=200, content_type='text/html', body='<html><body>Local login fixture</body></html>'))
                return context
            ramp_module.launch_persistent = launch
            def open_login(context, page):
                phase('login_navigation_begin')
                page.goto('https://costflow.test/login')
                phase('login_navigation_ready')
                return page
            worker.open_ramp_transactions_page = open_login
            def waiting_for_login(page, timeout):
                assert page.locator('body').inner_text() == 'Local login fixture'
                phase('login_wait_ready')
                accepted.set()
                return False
            worker.wait_for_ramp_transactions_ready = waiting_for_login
        window.show()
        worker.started.connect(lambda: phase('worker_started'))
        worker.finished.connect(lambda: phase('worker_finished'))
        phase('worker_start_requested')
        worker.start()
        poll = QTimer()
        close_started = None
        def close_when_loading():
            global close_started
            if accepted.is_set():
                poll.stop()
                setup_watchdog.stop()
                close_started = time.monotonic()
                close_watchdog.start(3000)
                phase('window_close_begin')
                window.close()
                phase('window_close_returned')
        poll.timeout.connect(close_when_loading)
        poll.start(25)
        def watchdog_expired(stage):
            phase('watchdog_expired', stage=stage, last_phase=phase_state['current'],
                  accepted=accepted.is_set(), close_requested=bool(getattr(window, '_v2_close_requested', False)))
            faulthandler.dump_traceback(all_threads=True)
            os._exit(7)
        # Browser/driver initialization is setup, not the shutdown terminal.
        # Both phases fail closed; shutdown has its own stricter three-second SLA.
        setup_watchdog = QTimer()
        setup_watchdog.setSingleShot(True)
        setup_watchdog.timeout.connect(lambda: watchdog_expired('setup'))
        setup_watchdog.start(20000)
        close_watchdog = QTimer()
        close_watchdog.setSingleShot(True)
        close_watchdog.timeout.connect(lambda: watchdog_expired('close'))
        phase('app_loop_begin')
        result = app.exec()
        phase('app_loop_exited', result=result)
        assert close_started is not None and time.monotonic() - close_started < 3
        from PyQt6 import sip
        assert accepted.is_set() and (sip.isdeleted(worker) or not worker.isRunning())
        release.set()
        server.shutdown()
        server.server_close()
        guard.release()
        phase('mutex_released')
        print('LOADING_PROCESS_CLOSED', flush=True)
        sys.exit(result)
    ''')
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    env.pop("COSTFLOW_ALLOW_MULTI_INSTANCE", None)
    log_path = tmp_path / "closing-process.log"
    with log_path.open("w", encoding="utf-8") as log:
        result = subprocess.run([sys.executable, "-c", script, app_id, str(tmp_path), loading_mode], env=env,
                                stdout=log, stderr=log, text=True, timeout=35, check=False)
    output = log_path.read_text(encoding="utf-8", errors="replace")
    assert result.returncode == 0, output
    assert "LOADING_PROCESS_CLOSED" in output
    assert "QThread: Destroyed" not in output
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


def test_close_cancels_ramp_refresh_waiting_for_third_party_login(main_window, qapp, tmp_path, monkeypatch):
    from contextlib import nullcontext

    from costflow.integrations import ramp_refresh

    entered, release = threading.Event(), threading.Event()
    worker = ramp_refresh.RampDataRefreshWorker(str(tmp_path), defer_import=True)
    page = SimpleNamespace(url="https://app.ramp.com/sign-in")
    monkeypatch.setattr(ramp_refresh, "sync_playwright", lambda: nullcontext(None))
    monkeypatch.setattr(worker, "get_ramp_browser_page", lambda _p: (None, page))
    monkeypatch.setattr(worker, "open_ramp_transactions_page", lambda _context, page: page)
    monkeypatch.setattr(worker, "is_blank_page", lambda _page: False)

    def waiting_for_login(_page, timeout):
        entered.set()
        return release.is_set()

    def forbid_export(_page):
        raise RuntimeError("test cleanup only: no export or import is permitted")

    monkeypatch.setattr(worker, "wait_for_ramp_transactions_ready", waiting_for_login)
    monkeypatch.setattr(worker, "click_ramp_export", forbid_export)
    main_window.source_refresh_workers = {"ramp": worker}
    worker.start()
    try:
        assert entered.wait(2)
        event = QCloseEvent()
        main_window.closeEvent(event)
        assert worker.wait(1000), "Closing CostFlow must end its indefinite third-party-login wait"
    finally:
        release.set()
        assert worker.wait(4000)
        qapp.processEvents()


def test_close_cancels_lark_profile_wait_and_does_not_start_queued_source(main_window, qapp, tmp_path, monkeypatch):
    from contextlib import nullcontext

    from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_SPEED_LARK
    from costflow.integrations import lark_refresh

    entered = threading.Event()
    held_lock = threading.Lock()
    held_lock.acquire()

    class BusyProfile:
        def acquire(self, *, timeout):
            entered.set()
            return held_lock.acquire(timeout=timeout)

        def release(self):
            held_lock.release()

    worker = lark_refresh.SpeedLarkRefreshWorker(str(tmp_path), defer_import=True)
    monkeypatch.setattr(lark_refresh, "sync_playwright", lambda: nullcontext(None))
    monkeypatch.setattr(lark_refresh, "LARK_BROWSER_PROFILE_LOCK", BusyProfile())
    started_sources, terminal_results = [], []
    monkeypatch.setattr(main_window, "_create_source_refresh_worker", lambda source: started_sources.append(source))
    monkeypatch.setattr(main_window, "_v2_record_source_refresh_failure", lambda *_args: None)
    main_window.source_refresh_workers = {SOURCE_SPEED_LARK: worker}
    main_window.pending_lark_sources = [SOURCE_PAYMENT_LARK]
    main_window.refresh_pending = {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}
    worker.finished.connect(main_window._start_next_lark_source_refresh)
    worker.succeeded.connect(lambda *_args: terminal_results.append("success"))
    worker.failed.connect(lambda *_args: terminal_results.append("failure"))
    worker.start()
    try:
        assert entered.wait(2)
        event = QCloseEvent()
        main_window.closeEvent(event)
        assert worker.wait(1000), "An occupied browser profile must not retain the closing process for 600 s"
        qapp.processEvents()
        assert held_lock.locked(), "Cancelling a waiter must not release another browser's profile lock"
        assert started_sources == [] and main_window.pending_lark_sources == []
        assert terminal_results == [], "A cancelled collection must not report success or launch an error dialog"
    finally:
        if held_lock.locked():
            held_lock.release()
        assert worker.wait(4000)
        qapp.processEvents()


def test_late_source_success_during_close_does_not_open_import(main_window, monkeypatch):
    main_window._v2_close_requested = True
    imports = []
    monkeypatch.setattr("costflow.services.business_api_read_models.business_api_read_models_enabled", lambda _db: True)
    monkeypatch.setattr(main_window, "_import_source_artifact_manual", lambda *args, **kwargs: imports.append(args))
    main_window.on_source_refresh_succeeded("ramp", "unused", "downloaded-before-close.csv")
    assert imports == []


def test_preapproved_close_confirmation_does_not_stop_an_open_windows_source_queue(main_window, monkeypatch):
    from costflow.constants import SOURCE_PAYMENT_LARK

    # IndependentViewWindow preapproves its close prompt while still open.
    main_window._v2_close_confirmation_granted = True
    main_window.pending_lark_sources = [SOURCE_PAYMENT_LARK]
    main_window.refresh_pending = {SOURCE_PAYMENT_LARK}
    main_window.source_refresh_workers = {}
    started = []
    monkeypatch.setattr(main_window, "_create_source_refresh_worker", lambda source: started.append(source))
    monkeypatch.setattr(main_window, "_v2_record_source_refresh_failure", lambda *_args: None)
    main_window._start_next_lark_source_refresh()
    assert started == [SOURCE_PAYMENT_LARK]

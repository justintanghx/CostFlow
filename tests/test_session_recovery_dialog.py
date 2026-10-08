"""Exercise session recovery errors through the controller's forced-close dialog."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMainWindow, QMessageBox

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.db import open_db
from costflow.services.business_api_client import build_business_api_client_from_cloud
from costflow.services.cloud import CloudClient, CloudSessionReadyError
from costflow.services.cloud_runtime import VerifiedSnapshotStore, build_cloud_runtime
from scripts.phase7s_pytest_lanes import complete_junit


class _SessionWindow(CloudAuthorityMixin, QMainWindow):
    def __init__(self, cloud):
        super().__init__()
        self._costflow_cloud = cloud
        self.closed_by_session = False
        self.losses = []

    def _v2_stop_presence(self):
        pass

    def _v2_on_cloud_session_lost(self, reason):
        self.losses.append(reason)

    def _v2_update_transient_read_only_state(self):
        pass

    def close(self):
        self.closed_by_session = True
        return super().close()


def test_revoked_refresh_handles_first_sdk_import(tmp_path):
    node = ("tests/test_session_recovery_dialog.py::"
            "test_server_rejected_access_token_renews_once_before_session_loss[revoked-business]")
    report = tmp_path / "first-sdk-import.xml"
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=",
         node, f"--junitxml={report}"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=30,
    )
    assert completed.returncode == 0
    assert complete_junit(report, [node])


@pytest.mark.parametrize("entry", ["heartbeat", "business", "runtime", "sse", "upload"])
@pytest.mark.parametrize("outcome", ["renewed", "rejected_again", "outage", "revoked", "revoked_before_refresh"])
def test_server_rejected_access_token_renews_once_before_session_loss(
    qapp, active_client, tmp_path, monkeypatch, entry, outcome,
):
    import base64

    cloud = active_client
    terminal = outcome in {"rejected_again", "revoked", "revoked_before_refresh"}
    expected_code = ("session_refresh_unavailable" if outcome == "outage" else
                     "session_revoked" if outcome.startswith("revoked") else "invalid_token")

    def token(suffix):
        # The desktop clock still considers the rejected access token current.
        payload = base64.urlsafe_b64encode(json.dumps({
            "sub": "user", "exp": int(time.time()) + 3600,
        }).encode()).decode().rstrip("=")
        return f"eyJhbGciOiJub25lIn0.{payload}.{suffix}"

    old_token, renewed_token = token("old"), token("renewed")
    cloud._business_access_token = old_token
    cloud._business_refresh_token = "refresh-1"
    refreshes, requests, dialogs = [], [], []

    # SDK clients subclass httpx.Client during their first import. Load the
    # real error class before replacing HTTP transports with fixture doubles.
    if outcome == "revoked":
        try:
            from supabase_auth.errors import AuthApiError
        except ImportError:
            from gotrue.errors import AuthApiError

    class Auth:
        def get_session(self):
            return SimpleNamespace(access_token=cloud._business_access_token,
                                   refresh_token=cloud._business_refresh_token,
                                   user=SimpleNamespace(id="user"))

        def refresh_session(self, refresh_token):
            refreshes.append(refresh_token)
            if outcome == "outage":
                raise OSError("temporary refresh outage")
            if outcome == "revoked":
                raise AuthApiError("refresh was revoked", 400, "refresh_token_not_found")
            return SimpleNamespace(access_token=renewed_token, refresh_token="refresh-2",
                                   user=SimpleNamespace(id="user"))

    cloud._client = SimpleNamespace(auth=Auth())
    original_client = httpx.Client
    original_async_client = httpx.AsyncClient

    def respond(request):
        requests.append(request)
        if request.headers["Authorization"] == f"Bearer {old_token}" or outcome == "rejected_again":
            return httpx.Response(401, json={"detail": {
                "code": "session_revoked" if outcome == "revoked_before_refresh" else "invalid_token",
                "message": "login token is invalid or expired",
            }})
        assert request.headers["Authorization"] == f"Bearer {renewed_token}"
        if entry == "sse":
            return httpx.Response(200, text=": heartbeat\n\n", headers={"Content-Type": "text/event-stream"})
        if entry == "upload":
            return httpx.Response(200, json={
                "run_id": "run-1", "status": "awaiting_confirmation", "preview_token": "preview-1",
            })
        return httpx.Response(200, json={"active": True, "user_id": "user"})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_async_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))

    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(threading, "Thread", ImmediateThread)
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: dialogs.append(args[2]))
    monkeypatch.setattr("costflow.app.controllers.cloud_authority.log_exception", lambda *args, **kwargs: None)
    window = _SessionWindow(cloud)
    runtime = None
    cloud._costflow_business_api_auth_failure_callback = window._v2_queue_business_api_session_lost
    cloud._costflow_business_api_session_boundary_callback = lambda *_args: pytest.fail(
        "access-token renewal must not invalidate/reload the complete local FLOW cache",
    )
    try:
        def request():
            nonlocal runtime
            if entry == "heartbeat":
                window._v2_heartbeat_tick()
            elif entry == "business":
                def transport(method, url, headers, body):
                    response = respond(httpx.Request(method, url, headers=headers, content=body))
                    return response.status_code, response.text

                api = build_business_api_client_from_cloud(None, cloud, transport=transport)
                api._request("POST", "/mutations", payload={"idempotency_key": "edit-1", "amount": "1.50"})
            elif entry == "upload":
                from costflow.services.raw_file_import_client import (
                    RawImportRequest,
                    build_raw_file_import_client_from_cloud,
                )

                path = tmp_path / "upload.csv"
                path.write_bytes(b"request,amount\n1,1.50\n")

                def transport(method, url, headers, body, timeout):
                    response = respond(httpx.Request(method, url, headers=headers, content=b"".join(body)))
                    return response.status_code, response.content

                client = build_raw_file_import_client_from_cloud(None, cloud, transport=transport)
                result = client.upload(RawImportRequest(
                    import_type="source_speed_lark", file_path=str(path), org_id="org",
                    actor_session_id=cloud.session_id(), idempotency_key="upload-1",
                ))
                assert result["run_id"] == "run-1"
            else:
                from costflow.services.cloud_runtime import CloudScope

                runtime = build_cloud_runtime(None, cloud, cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite"))
                runtime._adapter.set_session_boundary_callback(cloud._costflow_business_api_session_boundary_callback)
                if entry == "runtime":
                    runtime._adapter._request("POST", "/mutations", json_body={"amount": "1.50"},
                                              idempotency_key="edit-1", expected_user_id="user")
                else:
                    assert list(runtime._adapter.stream_scope_changes(
                        CloudScope("user", "org", "project", "flow"), last_event_id=73,
                    )) == []

        if outcome != "renewed" and entry != "heartbeat":
            with pytest.raises(Exception) as caught:
                request()
            assert caught.value.code == expected_code
            if terminal and entry in {"runtime", "sse"}:
                window._v2_handle_cloud_auth_failure(caught.value)
        else:
            request()
        window._v2_flush_presence_warning()
        assert window.closed_by_session is terminal
        assert bool(dialogs) is terminal
        assert cloud.is_session_ready is not terminal
        assert refreshes == ([] if outcome == "revoked_before_refresh" else ["refresh-1"])
        assert len(requests) == (2 if outcome in {"renewed", "rejected_again"} else 1)
        if len(requests) == 2:
            assert requests[0].content == requests[1].content
            for key in ("Idempotency-Key", "X-CostFlow-Actor-Session-Id", "Last-Event-ID"):
                assert requests[0].headers.get(key) == requests[1].headers.get(key)
            if entry != "sse":
                assert requests[0].headers.get("X-CostFlow-Operation-Id") == requests[1].headers.get("X-CostFlow-Operation-Id")
        if outcome == "renewed":
            assert cloud._business_refresh_token == "refresh-2"
        if outcome == "outage":
            assert cloud._business_refresh_token == "refresh-1"
    finally:
        if runtime is not None:
            runtime.close()
        QMainWindow.close(window)


def test_admin_step_up_rejection_never_substitutes_an_ordinary_login_token(active_client, monkeypatch):
    cloud = active_client
    original_client = httpx.Client
    requests = []

    def respond(request):
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer pinned-step-up-token"
        return httpx.Response(401, json={"code": "invalid_token"})

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    monkeypatch.setattr(cloud, "refresh_access_token", lambda *_args: pytest.fail("cannot replace step-up proof"))
    with pytest.raises(RuntimeError):
        cloud.admin_reset_password("target-user", "local-test-password", access_token="pinned-step-up-token")
    assert len(requests) == 1


@pytest.mark.parametrize("entry", ["heartbeat", "runtime", "business"])
@pytest.mark.parametrize("sdk_entry", ["get_session", "refresh_session"])
@pytest.mark.parametrize("sdk_code,status,terminal_code", [
    ("refresh_token_not_found", 400, "session_revoked"),
    ("refresh_token_already_used", 400, "session_revoked"),
    ("session_not_found", 400, "session_revoked"),
    ("session_expired", 401, "session_expired"),
    ("user_banned", 403, "invalid_token"),
    ("request_timeout", 408, ""),
    ("over_request_rate_limit", 429, ""),
    ("unexpected_failure", 503, ""),
    ("session_not_found", 503, ""),
    (None, 400, ""),
])
def test_sdk_refresh_rejections_reach_the_existing_session_boundary(
    qapp, active_client, tmp_path, monkeypatch, entry, sdk_entry, sdk_code, status, terminal_code,
):
    import base64

    try:
        from supabase_auth.errors import AuthApiError
    except ImportError:
        from gotrue.errors import AuthApiError

    cloud = active_client
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "user", "exp": int(time.time()) - 5}).encode()).decode().rstrip("=")
    cloud._business_access_token = f"eyJhbGciOiJub25lIn0.{payload}.expired"
    cloud._business_refresh_token = "test-refresh"
    sdk_error = AuthApiError("revoked wording alone must not classify this error", status, sdk_code)

    class Auth:
        def get_session(self):
            if sdk_entry == "get_session":
                raise sdk_error
            return SimpleNamespace(access_token=cloud._business_access_token, refresh_token="test-refresh", user=SimpleNamespace(id="user"))

        def refresh_session(self, refresh_token):
            assert refresh_token == "test-refresh"
            raise sdk_error

    cloud._client = SimpleNamespace(auth=Auth())
    window = _SessionWindow(cloud)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: dialogs.append(args[2]))
    monkeypatch.setattr("costflow.app.controllers.cloud_authority.log_exception", lambda *args, **kwargs: None)
    runtime = None
    try:
        if entry == "heartbeat":
            class ImmediateThread:
                def __init__(self, *, target, daemon):
                    self.target = target

                def start(self):
                    self.target()

            monkeypatch.setattr(threading, "Thread", ImmediateThread)
            monkeypatch.setattr(QTimer, "singleShot", lambda *args: None)
            window._v2_heartbeat_tick()
        else:
            if entry == "runtime":
                runtime = build_cloud_runtime(None, cloud, cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite"))

                def request():
                    return runtime._adapter._request("GET", "/read-models/projects")
            else:
                api = build_business_api_client_from_cloud(
                    None, cloud, auth_failure_callback=window._v2_queue_business_api_session_lost,
                )
                request = api.read_projects
            with pytest.raises(Exception) as caught:
                request()
            if entry == "runtime":
                window._v2_finish_navigation_catalog_failure(caught.value)
            assert caught.value.code == (terminal_code or "session_refresh_unavailable")
        window._v2_flush_presence_warning()
        assert bool(dialogs) is bool(terminal_code)
        assert window.closed_by_session is bool(terminal_code)
        assert cloud.is_logged_in is not bool(terminal_code)
        if terminal_code:
            assert window.losses[0]["reason_code"] == terminal_code
    finally:
        if runtime is not None:
            runtime.close()
        QMainWindow.close(window)


@pytest.mark.parametrize("sdk_entry", ["get_session", "refresh_session"])
def test_rejected_refresh_from_superseded_login_does_not_clear_new_login(active_client, sdk_entry):
    import base64

    try:
        from supabase_auth.errors import AuthApiError
    except ImportError:
        from gotrue.errors import AuthApiError

    cloud = active_client
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "user", "exp": int(time.time()) - 5}).encode()).decode().rstrip("=")
    cloud._business_access_token = f"eyJhbGciOiJub25lIn0.{payload}.expired"
    cloud._business_refresh_token = "old-refresh"

    def rejected_old_refresh():
        cloud._business_access_token = "new-login-token"
        cloud._business_refresh_token = "new-refresh"
        # A new login by the same user must also supersede the old refresh.
        raise AuthApiError("old session was rejected", 400, "session_not_found")

    class Auth:
        def get_session(self):
            if sdk_entry == "get_session":
                return rejected_old_refresh()
            return SimpleNamespace(access_token=cloud._business_access_token, refresh_token="old-refresh")

        def refresh_session(self, refresh_token):
            return rejected_old_refresh()

    cloud._client = SimpleNamespace(auth=Auth())
    assert cloud._access_token() == "new-login-token"
    assert cloud.is_logged_in and cloud.current_user_id() == "user"
    assert cloud._business_refresh_token == "new-refresh"


def test_completed_refresh_does_not_replace_a_new_login_by_the_same_user(active_client):
    import base64

    cloud = active_client

    def token(expiry, suffix):
        payload = base64.urlsafe_b64encode(json.dumps({"sub": "user", "exp": expiry}).encode()).decode().rstrip("=")
        return f"eyJhbGciOiJub25lIn0.{payload}.{suffix}"

    cloud._business_access_token = token(int(time.time()) - 5, "expired")
    cloud._business_refresh_token = "old-refresh"

    class Auth:
        def get_session(self):
            return SimpleNamespace(access_token=cloud._business_access_token, refresh_token="old-refresh")

        def refresh_session(self, refresh_token):
            cloud._business_access_token = "new-login-token"
            cloud._business_refresh_token = "new-refresh"
            return SimpleNamespace(access_token=token(int(time.time()) + 3600, "old-session-refreshed"),
                                   refresh_token="old-rotated-refresh", user=SimpleNamespace(id="user"))

    cloud._client = SimpleNamespace(auth=Auth())
    assert cloud._access_token() == "new-login-token"
    assert cloud._business_refresh_token == "new-refresh"


@pytest.fixture
def active_client(tmp_path):
    db = open_db(str(tmp_path / "session.db"))
    cloud = CloudClient(db)
    # Start at an already published login; the actual revalidation and token
    # access methods remain in use throughout the failure/recovery sequence.
    cloud._business_access_token = "local-test-token"
    cloud._user_id = "user"
    cloud._org_id = "org"
    cloud._project_ids = ("project",)
    cloud._session_ready = True
    yield cloud
    db.close()


@pytest.mark.parametrize("entry", ["runtime", "business", "token_refresh"])
@pytest.mark.parametrize("code", ["session_backend_unavailable", "auth_backend_unavailable", "session_refresh_unavailable"])
def test_temporary_session_failure_never_reaches_forced_close_dialog(
    qapp, active_client, tmp_path, monkeypatch, entry, code,
):
    cloud = active_client
    window = _SessionWindow(cloud)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: dialogs.append(args[2]))
    monkeypatch.setattr("costflow.app.controllers.cloud_authority.log_exception", lambda *args, **kwargs: None)
    responses = [401, 200]

    def unavailable(*args, **kwargs):
        raise CloudSessionReadyError("temporary transport failure", code=code, diagnostics_id="temporary-1")

    monkeypatch.setattr(cloud, "session_heartbeat", unavailable)
    runtime = None
    if entry == "runtime":
        runtime = build_cloud_runtime(None, cloud, cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite"))
        runtime._adapter._client.close()

        def respond(request):
            status = responses.pop(0)
            return httpx.Response(status, json={"code": "session_unknown"} if status == 401 else {"payload": []})

        runtime._adapter._client = httpx.Client(transport=httpx.MockTransport(respond))
        runtime._adapter._snapshot_client_factory = lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(respond))
        def request():
            return runtime._adapter._request("GET", "/read-models/projects")
    else:
        def transport(*args):
            status = responses.pop(0)
            return status, json.dumps({"code": "session_unknown"} if status == 401 else {"payload": []})

        api = build_business_api_client_from_cloud(
            None, cloud, transport=transport,
            auth_failure_callback=window._v2_queue_business_api_session_lost,
        )
        request = api.read_projects
        if entry == "token_refresh":
            responses[:] = [200]
            monkeypatch.setattr(cloud, "_synchronize_supabase_session", unavailable)
    try:
        with pytest.raises(Exception) as caught:
            request()
        if entry == "runtime":
            window._v2_finish_navigation_catalog_failure(caught.value)
        window._v2_flush_presence_warning()
        assert dialogs == [], "temporary transport failure displayed the session-ended modal"
        assert window.closed_by_session is False
        assert cloud.is_logged_in is True
        assert cloud.current_user_id() == "user"
        assert caught.value.code == code
        assert caught.value.diagnostics_id == "temporary-1"

        monkeypatch.setattr(cloud, "_synchronize_supabase_session", lambda: None)
        monkeypatch.setattr(cloud, "session_heartbeat", lambda **kwargs: {
            "active": True, "user_id": "user", "org_id": "org", "project_ids": ["project"],
        })
        cloud.ensure_active_session(force=True)
        assert request() == {"payload": []}
        assert window.closed_by_session is False
    finally:
        if runtime is not None:
            runtime.close()
        QMainWindow.close(window)


@pytest.mark.parametrize("entry", ["runtime", "business"])
@pytest.mark.parametrize("code", ["invalid_token", "session_revoked", "session_expired"])
def test_rejected_session_still_reaches_forced_close_dialog(
    qapp, active_client, tmp_path, monkeypatch, entry, code,
):
    cloud = active_client
    window = _SessionWindow(cloud)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: dialogs.append(args[2]))
    monkeypatch.setattr("costflow.app.controllers.cloud_authority.log_exception", lambda *args, **kwargs: None)

    def rejected(*args, **kwargs):
        raise CloudSessionReadyError("explicit rejection", code=code, diagnostics_id="rejected-1")

    monkeypatch.setattr(cloud, "session_heartbeat", rejected)
    runtime = None
    if entry == "runtime":
        runtime = build_cloud_runtime(None, cloud, cache=VerifiedSnapshotStore(tmp_path / "cache.sqlite"))
        runtime._adapter._client.close()
        runtime._adapter._client = httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(401, json={"code": "session_unknown"}),
        ))
        runtime._adapter._snapshot_client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(401, json={"code": "session_unknown"})))
        def request():
            return runtime._adapter._request("GET", "/read-models/projects")
    else:
        api = build_business_api_client_from_cloud(
            None, cloud, transport=lambda *args: (401, '{"code":"session_unknown"}'),
            auth_failure_callback=window._v2_queue_business_api_session_lost,
        )
        request = api.read_projects
    try:
        with pytest.raises(Exception) as caught:
            request()
        if entry == "runtime":
            window._v2_finish_navigation_catalog_failure(caught.value)
        window._v2_flush_presence_warning()
        assert len(dialogs) == 1
        assert "rejected-1" in dialogs[0]
        assert window.closed_by_session is True
        assert cloud.is_logged_in is False
        assert cloud.current_user_id() == ""
    finally:
        if runtime is not None:
            runtime.close()
        QMainWindow.close(window)


@pytest.mark.parametrize("failure", ["tls", "timeout", 429, 502, 503, 401, 403])
def test_real_heartbeat_http_failure_and_recovery_keep_temporary_errors_out_of_close_dialog(
    qapp, active_client, monkeypatch, failure,
):
    cloud = active_client
    window = _SessionWindow(cloud)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: dialogs.append(args[2]))
    monkeypatch.setattr("costflow.app.controllers.cloud_authority.log_exception", lambda *args, **kwargs: None)
    monkeypatch.setattr(QTimer, "singleShot", lambda *args: None)

    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(threading, "Thread", ImmediateThread)
    original_client = httpx.Client
    responses = [failure]

    def respond(request):
        assert request.url.path.endswith("/sessions/heartbeat")
        response = responses.pop(0)
        if response == "tls":
            raise httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING]", request=request)
        if response == "timeout":
            raise httpx.ConnectTimeout("TLS handshake timed out", request=request)
        if response == 200:
            return httpx.Response(200, json={
                "active": True, "user_id": "user", "org_id": "org", "project_ids": ["project"],
            })
        return httpx.Response(response, json={
            "code": "invalid_token" if response in {401, 403} else "http_error",
            "diagnostics_id": "heartbeat-1",
        })

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(respond), **kwargs,
    ))
    try:
        window._v2_heartbeat_tick()
        window._v2_flush_presence_warning()
        terminal = failure in {401, 403}
        assert window.closed_by_session is terminal
        assert cloud.is_logged_in is not terminal
        assert len(dialogs) == int(terminal)
        if not terminal:
            assert window._v2_presence_unavailable_reason["reason_code"] == "session_backend_unavailable"
            responses[:] = [200]
            window._v2_heartbeat_tick()
            window._v2_flush_presence_warning()
            assert window._v2_presence_unavailable_reason == ""
            assert cloud.current_user_id() == "user"
            assert not window.closed_by_session
    finally:
        QMainWindow.close(window)


@pytest.mark.parametrize("failure", [429, 503, "disconnect"])
def test_loopback_heartbeat_recovers_then_revocation_closes_once(qapp, active_client, monkeypatch, failure):
    """Actual HTTP transport and background heartbeat; not real IdP/JWT qualification."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from tests.test_cloud_view_authority import _wait_until

    state = {"response": failure, "requests": 0}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/sessions/heartbeat"
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            state["requests"] += 1
            status = state["response"]
            if status == "disconnect":
                self.close_connection = True
                return
            body = json.dumps({"active": True, "user_id": "user", "org_id": "org", "project_ids": ["project"]}
                if status == 200 else {"code": "session_revoked" if status == 401 else "auth_backend_unavailable",
                    "diagnostics_id": "owned-loopback-probe"}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    cloud = active_client
    cloud._admin_api_url_override = f"http://127.0.0.1:{server.server_port}"
    window = _SessionWindow(cloud)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: dialogs.append(args[2]))
    try:
        window._v2_heartbeat_tick()
        assert _wait_until(qapp, lambda: bool(window.__dict__.get("_v2_pending_presence_warning")))
        window._v2_flush_presence_warning()
        assert cloud.is_logged_in and not dialogs and not window.closed_by_session
        state["response"] = 200
        window._v2_heartbeat_tick()
        assert _wait_until(qapp, lambda: bool(window.__dict__.get("_v2_pending_presence_recovered")))
        window._v2_flush_presence_warning()
        assert not window._v2_presence_unavailable_reason and cloud.current_user_id() == "user"
        state["response"] = 401
        window._v2_heartbeat_tick()
        assert _wait_until(qapp, lambda: bool(window.__dict__.get("_v2_pending_session_loss")))
        window._v2_flush_presence_warning()
        assert len(dialogs) == 1 and window.closed_by_session and not cloud.is_logged_in
        window._v2_flush_presence_warning()
        assert len(dialogs) == 1
        assert state["requests"] == 3
    finally:
        QMainWindow.close(window)
        server.shutdown()
        server.server_close()
        serving.join(5)
        assert not serving.is_alive()

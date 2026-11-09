"""A temporary snapshot timeout must recover without another user click."""

import pytest

from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until


def _cold_window(window, qapp, *, always_fail=False, code="transport_unavailable", status=0):
    from costflow.services.cloud_runtime import CloudRuntimeError

    scope = _Scope("acct", "org", "project-cold", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="reconnected")})
    original = runtime.load_authoritative_snapshot
    calls = []

    def load(request_scope):
        if request_scope.view_key != "flow":
            return original(request_scope)
        calls.append(request_scope)
        if always_fail or len(calls) == 1:
            error = CloudRuntimeError("initial read unavailable after transport retry")
            error.code = code
            error.status_code = status
            raise error
        return original(request_scope)

    runtime.load_authoritative_snapshot = load
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project-cold",
        authorized_project_ids=("project-cold",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: bool(window._v2_cloud_publication_error))
    return scope, calls


def test_initial_transport_failure_recovers_without_another_view_click(loaded_window, qapp):
    window = loaded_window
    scope, calls = _cold_window(window, qapp)
    assert window._v2_cloud_snapshot is None
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert calls == [scope, scope]
    assert window._v2_cloud_snapshot.scope == scope
    assert not window._v2_cloud_publication_error


def test_complete_project_flow_recovers_after_real_http_disconnect(
    loaded_window, qapp, tmp_path, monkeypatch,
):
    """Full loading still needs recovery when the first network reads break."""
    import json
    import threading
    from dataclasses import asdict
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlsplit

    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
        canonical_content_hash,
        canonical_flow_content_hash,
    )
    from tests.test_cloud_runtime import _manifest, _Protector
    from tests.test_cloud_view_authority import _payload, _row

    scope = CloudScope("acct", "org", "project-http", "flow")
    rows = [_row(f"leaf-{i}", values={"flow_detail": f"detail-{i}"}) for i in range(775)]
    payload = _payload(scope, rows=rows)
    payload["presentation"]["authority_evidence"]["project_row_counts"] = {scope.project_id: 775}
    full_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"] = {
        "cursor": "", "next_cursor": "", "has_more": False,
        "page_count": 775, "total_count": 775, "query_hash": "",
        "logical_hash": full_hash, "full_content_hash": full_hash, "result_content_hash": full_hash,
    }
    footer = {
        "schema_version": "flow_footer.v1", "projection_revision": "flow-r1",
        "scope_hash": "fixture-project-http", "query_hash": "", "total_count": 775,
        "result_content_hash": full_hash, "values": {"flow_amount": 0, "split_amount": 0},
    }
    payload["presentation"]["metadata"]["authoritative_footer"] = {
        **footer, "content_hash": canonical_content_hash(footer),
    }
    manifest = _manifest("flow-r1", payload, 1, scope=scope)
    wire = asdict(manifest) | {"scope_key": scope.project_id, "view_key": "flow"}
    requests = []
    metadata_requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib HTTP hook
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            if query.get("view_key") == ["source_metadata"]:
                # Source status has its own lifecycle. Do not consume FLOW's
                # socket-failure budget or return a FLOW envelope for its scope.
                metadata_requests.append((parsed.path, query))
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"detail":{"code":"snapshot_unavailable"}}')
                return
            if not parsed.path.startswith("/runtime/snapshots"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"entries":[]}')
                return
            requests.append((parsed.path, query))
            if len(requests) <= 2:
                # Exhaust the adapter's one safe GET retry with real socket EOF.
                self.close_connection = True
                return
            body = wire if parsed.path.endswith("/manifest") else {**wire, "manifest": wire, "payload": payload}
            encoded = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    adapter = HttpxCloudRuntimeAdapter(
        base_url=f"http://127.0.0.1:{server.server_address[1]}",
        token_provider=lambda: "fixture-token", session_id_provider=lambda: "fixture-session",
        session_registrar=lambda: SessionReady("acct", "fixture-session", True),
    )
    runtime = HttpCloudRuntime(
        adapter, cache=VerifiedSnapshotStore(tmp_path / "full-flow.sqlite", protector=_Protector()),
        authorized_project_ids=(scope.project_id,),
    )
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    failures = []
    def capture_error(error, **_kwargs):
        failures.append((type(error).__name__, str(error)))
        return "fixture-diagnostic"
    monkeypatch.setattr("costflow.app.controllers.cloud_authority.record_error_diagnostic", capture_error)
    # This probe owns snapshot HTTP; SSE has separate real disconnect coverage.
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_args: None)
    window._v2_configure_cloud_runtime(
        runtime, account_id=scope.account_id, org_id=scope.org_id, project_id=scope.project_id,
        authorized_project_ids=(scope.project_id,), scope_factory=CloudScope,
    )
    window._v2_view_mode = ViewMode.FLOW
    try:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: bool(window._v2_cloud_publication_error)), (requests, failures)
        assert window._v2_cloud_snapshot is None
        assert not window.__dict__.get("_v2_cloud_session_loss_applied")
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), (requests, failures)
        assert window._v2_cloud_snapshot.total_count == 775
        assert len(window._v2_cloud_snapshot.rows) == 775
        shown = window._v2_dyn_grid.grid_model().rows()
        assert len(shown) == 775
        assert {row.raw_cells["flow_detail"] for row in shown} == {f"detail-{i}" for i in range(775)}
        assert all(query["complete_flow"] == ["true"] for _, query in requests)
        assert len(requests) == 4
        assert metadata_requests
        assert not window._v2_cloud_publication_error
    finally:
        runtime.close()
        server.shutdown()
        server.server_close()
        serving.join(2)


@pytest.mark.parametrize("boundary", ["close", "scope", "session"])
def test_initial_read_recovery_obeys_current_boundary(loaded_window, qapp, boundary):
    window = loaded_window
    _scope, calls = _cold_window(window, qapp)
    retry = window._v2_cloud_read_recovery_timer
    retry.stop()
    if boundary == "close":
        window._v2_close_requested = True
    elif boundary == "scope":
        window._v2_cloud_project_id = "another-project"
        window._v2_cloud_selected_project_ids = ("another-project",)
    else:
        window._v2_cloud_fail_closed_reason = "session_changed"
    retry.timeout.emit()
    qapp.processEvents()
    assert len(calls) == 1
    assert window._v2_cloud_snapshot is None


def test_initial_read_recovery_slows_after_three_retries(loaded_window, qapp):
    window = loaded_window
    _scope, calls = _cold_window(window, qapp, always_fail=True)
    for expected_calls in (2, 3, 4):
        timer = window._v2_cloud_read_recovery_timer
        timer.stop()
        timer.timeout.emit()
        assert _wait_until(qapp, lambda expected=expected_calls: (
            len(calls) == expected
            and window.__dict__.get("_v2_cloud_loading_scope") is None
            and bool(window._v2_cloud_publication_error)
        ))
    timer = window._v2_cloud_read_recovery_timer
    assert timer is not None and timer.isActive()
    assert timer.isSingleShot() and timer.interval() == 60_000
    timer.stop()
    timer.timeout.emit()
    assert _wait_until(qapp, lambda: len(calls) == 5
                       and window.__dict__.get("_v2_cloud_loading_scope") is None
                       and bool(window._v2_cloud_publication_error))
    assert window._v2_cloud_read_recovery_timer.interval() == 60_000
    assert window._v2_cloud_snapshot is None
    assert not window._v2_dispatch_authoritative_mutation(object())


@pytest.mark.parametrize("code,status", [
    ("permission_denied", 403), ("client_version_unsupported", 426),
    ("snapshot_invalid", 400), ("runtime_project_repair_required", 503),
])
def test_initial_nontransport_rejection_is_not_retried(loaded_window, qapp, code, status):
    window = loaded_window
    _scope, calls = _cold_window(window, qapp, code=code, status=status)
    timer = window.__dict__.get("_v2_cloud_read_recovery_timer")
    assert timer is None or not timer.isActive()
    assert len(calls) == 1


def test_cached_view_recovers_without_another_user_action(loaded_window, qapp):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="last-known")})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                     authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    calls = []

    def recover(_scope):
        calls.append(_scope)
        if len(calls) == 1:
            raise TimeoutError("same timeout as the reported cached manifest failure")
        return _envelope(scope, marker="fresh-after-reconnect")

    runtime.load_authoritative_snapshot = recover
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_showing_last_known)
    assert window._v2_cloud_publication_error
    assert not window._v2_dispatch_authoritative_mutation(object())
    assert _wait_until(qapp, lambda: len(calls) == 2 and not window._v2_cloud_showing_last_known)
    assert not window._v2_cloud_publication_error
    assert any(row.raw_cells.get("flow_detail") == "fresh-after-reconnect"
               for row in window._v2_dyn_grid.grid_model().rows())


def test_open_independent_window_recovers_without_being_treated_as_closed(loaded_window, qapp):
    owner = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="last-known")})
    owner._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                     authorized_project_ids=("project",), scope_factory=_Scope)
    owner._v2_view_mode = ViewMode.FLOW
    assert owner._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: owner._v2_cloud_snapshot is not None)
    owner._v2_top_toolbar.btn_open_independent.click()
    child = owner._v2_independent_views[0]
    assert child.isVisible()
    # This flag skips the child confirmation dialog; it does not mean closed.
    assert child._v2_close_confirmation_granted
    calls = []

    def recover(request_scope):
        calls.append(request_scope)
        if len(calls) == 1:
            raise TimeoutError("independent view temporary disconnect")
        return _envelope(scope, marker="child-recovered")

    runtime.load_authoritative_snapshot = recover
    try:
        assert child._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: child._v2_cloud_showing_last_known)
        assert _wait_until(qapp, lambda: len(calls) == 2 and not child._v2_cloud_showing_last_known)
        assert child.isVisible()
        assert not child._v2_cloud_publication_error
        assert any(row.raw_cells.get("flow_detail") == "child-recovered"
                   for row in child._v2_dyn_grid.grid_model().rows())
    finally:
        child.close()
        assert _wait_until(qapp, lambda: not owner._v2_independent_views)


@pytest.mark.parametrize("boundary", ["close", "scope", "session"])
def test_pending_recovery_cannot_restart_after_boundary(loaded_window, qapp, boundary):
    from tests.test_cached_readonly_editing import _stale_window

    window = loaded_window
    runtime, _snapshot = _stale_window(window, qapp)
    retry = window._v2_cloud_read_recovery_timer
    calls = []
    runtime.load_authoritative_snapshot = lambda scope: calls.append(scope)
    if boundary == "close":
        window._v2_close_requested = True
    elif boundary == "scope":
        window._v2_cloud_project_id = "another-project"
        window._v2_cloud_selected_project_ids = ("another-project",)
    else:
        window._v2_cloud_fail_closed_reason = "session_changed"
    retry.stop()
    retry.timeout.emit()
    qapp.processEvents()
    assert calls == []
    assert window._v2_cloud_showing_last_known

"""A complete disk cache must paint and remain usable while HTTP is stalled."""

import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from PyQt6.QtCore import QThread, QTimer

from costflow.services.cloud_runtime import (
    HttpCloudRuntime,
    SnapshotEnvelope,
    VerifiedSnapshotStore,
)
from costflow.services.flow_bucket_hash import bundle_root_context
from costflow.services.flow_row_store import FlowRowStore
from costflow.services.ui_responsiveness import UiEventLoopGapProbe
from costflow.views.grid_columns import ViewMode
from tests.test_cloud_runtime import _Adapter, _manifest, _Protector, _scope
from tests.test_cloud_view_authority import _envelope, _wait_until


@pytest.mark.parametrize("outage", [False, True])
def test_disk_flow_paints_before_http_and_keeps_local_reads(
    loaded_window, qapp, tmp_path, monkeypatch, record_property, outage,
):
    scope = _scope(project_id="project")
    base = _envelope(scope, flow_row_count=40003 if not outage else 10)
    payload = {**base.payload, "projection_revision": "flow:r1", "complete": True}
    payload["presentation"]["authority_evidence"]["project_row_counts"] = {scope.project_id: len(payload["rows"])}
    payload["rows"] = FlowRowStore(bundle_root_context(
        {"scope_key": scope.project_id, "view_key": "flow", "revision": "flow:r1"}, payload), payload["rows"])
    manifest = replace(_manifest("flow:r1", payload, 7, scope=scope),
                       content_hash_schema="flow_bucket_root.v1", content_hash=payload["rows"].bucket_index.root)
    envelope = SnapshotEnvelope(manifest, payload)
    path = tmp_path / "verified.sqlite"
    VerifiedSnapshotStore(path, protector=_Protector()).activate_page(envelope)
    entered, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            entered.set()
            if not release.wait(90):
                return
            self.send_response(503 if outage else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    class Adapter(_Adapter):
        def fetch_snapshot_manifest(self, requested):
            assert requested == scope
            with httpx.Client(trust_env=False, timeout=90) as client:
                response = client.get(f"http://127.0.0.1:{server.server_port}/manifest")
            if response.status_code == 503:
                raise TimeoutError("controlled response-header outage")
            return super().fetch_snapshot_manifest(requested)

    adapter = Adapter([envelope.manifest], [])
    runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(path, protector=_Protector()),
                               authorized_project_ids=(scope.project_id,))
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id=scope.account_id, org_id=scope.org_id,
        project_id=scope.project_id, authorized_project_ids=(scope.project_id,), scope_factory=type(scope))
    window._v2_view_mode = ViewMode.FLOW
    window._v2_flow_group_by_cost_code = True
    assert window._v2_cloud_scope_for_mode(ViewMode.FLOW) == scope
    window.resize(1200, 800)
    window.show()
    qapp.processEvents()
    # SSE is a separate unchanged transport; this test holds the bootstrap HTTP read.
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *args: None)
    original = window._v2_cloud_local_display_rows
    main_thread_grouping = []

    def observe(*args, **kwargs):
        result = original(*args, **kwargs)
        if QThread.currentThread() is qapp.thread():
            main_thread_grouping.append(True)
        return result

    monkeypatch.setattr(window, "_v2_cloud_local_display_rows", observe)
    gap = UiEventLoopGapProbe()
    timer = QTimer(window)
    timer.setInterval(20)
    timer.timeout.connect(gap.record)
    try:
        started = time.perf_counter()
        gap.record()
        timer.start()
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, entered.is_set, timeout=60)
        assert _wait_until(qapp, lambda: window._v2_cloud_showing_last_known, timeout=60)
        window._v2_dyn_grid.viewport().repaint()
        gap.record()
        timer.stop()
        record_property("cache_received_verified_painted_ms", (time.perf_counter() - started) * 1000)
        record_property("maximum_ui_gap_ms", gap.snapshot().maximum_ms)
        assert gap.snapshot().maximum_ms < 1000, "cache display must not monopolize the UI thread"
        snapshot = window._v2_cloud_snapshot
        assert len(snapshot.rows) == len(envelope.payload["rows"])
        assert window._v2_flow_base_is_complete()
        assert not release.is_set(), "cache presentation must finish before the HTTP response"
        assert runtime.peek_verified_snapshot(scope) is None
        assert window._v2_cloud_authority_state.current(scope) is None
        assert not window._v2_dispatch_authoritative_mutation(object())
        assert not window._v2_require_complete_flow(lambda: None)
        assert not window._v2_prepare_search_rows("leaf", object())
        assert adapter.snapshot_calls == 0
        assert not main_thread_grouping, "complete cached display must be prepared on the worker"
        release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot_worker is None, timeout=30)
        assert window._v2_flow_base_is_complete()
        assert window._v2_cloud_snapshot.content_hash == snapshot.content_hash
        assert bool(window._v2_cloud_showing_last_known) == outage
        assert adapter.snapshot_calls == 0
    finally:
        timer.stop()
        release.set()
        _wait_until(qapp, lambda: window._v2_cloud_snapshot_worker is None, timeout=30)
        recovery = window.__dict__.get("_v2_cloud_read_recovery_timer")
        if recovery is not None:
            recovery.stop()
        server.shutdown()
        server.server_close()
        thread.join(2)

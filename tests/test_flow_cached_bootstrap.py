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
        assert not main_thread_grouping, "complete cached display must be prepared on the worker"
        if outage:
            import csv
            from unittest.mock import Mock

            with monkeypatch.context() as offline:
                offline.setattr(runtime, "load_validated_view_snapshot", Mock(side_effect=AssertionError("reread")))
                offline.setattr(window, "_v2_request_flow_query", Mock(side_effect=AssertionError("query")))
                offline.setattr(window, "_v2_start_flow_prefetch", Mock(side_effect=AssertionError("prefetch")))
                outfile = tmp_path / "visible.csv"
                offline.setattr("costflow.app.main_window.QFileDialog.getSaveFileName", lambda *a: (str(outfile), ""))
                offline.setattr("costflow.app.main_window.QMessageBox.information", lambda *a: None)
                expected = window._v2_grid_export_rows()
                assert expected and any("cloud" in row.values() for row in expected)
                window.export_data("csv")
                with outfile.open(encoding="utf-8-sig", newline="") as exported:
                    assert list(csv.DictReader(exported)) == expected
                from openpyxl import load_workbook

                workbook_path = tmp_path / "visible.xlsx"
                offline.setattr(window, "_v2_pick_export_language", lambda: "en")
                offline.setattr("costflow.app.main_window.QFileDialog.getSaveFileName", lambda *a: (str(workbook_path), ""))
                offline.setattr(window, "_v2_grid_export_rows", Mock(side_effect=AssertionError("extra CSV scan")))
                window.export_data("excel")
                book = load_workbook(workbook_path, read_only=True)
                try:
                    assert any("cloud" in row for row in book.active.values)
                finally:
                    book.close()
                window._v2_apply_header_filters()
                window._v2_apply_filters(immediate=True)
                assert not release.is_set()
        assert adapter.snapshot_calls == 0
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


@pytest.mark.parametrize("response", ["immediate", "stalled", "offline", "revoked"])
def test_grouped_cache_preparation_overlaps_manifest_without_double_publication(qapp, monkeypatch, response):
    from concurrent.futures import Future
    from types import SimpleNamespace

    from costflow.services.cloud_runtime import CloudRuntimeAuthError
    from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker

    class Rows(list):
        _prepared_display_read = True

    scope = _scope(project_id="project")
    snapshot = SimpleNamespace(scope=scope, rows=Rows([1]), revision="r1", projection_revision="r1",
                               content_hash="hash", source_manifest=None, payload={})
    entered, finish_manifest, release_grid = threading.Event(), threading.Event(), threading.Event()
    waiting_for_grid = threading.Event()
    result = Future.result
    worker_thread = []

    def observe_wait(future, *args, **kwargs):
        if worker_thread and threading.get_ident() == worker_thread[0]:
            waiting_for_grid.set()
        return result(future, *args, **kwargs)

    monkeypatch.setattr(Future, "result", observe_wait)
    runtime = SimpleNamespace(load_last_known_snapshot=lambda _scope: None,
                              load_grouped_flow_preview=lambda _scope: snapshot)
    def load(*args, **kwargs):
        worker_thread.append(threading.get_ident())
        entered.set()
        assert finish_manifest.wait(10)
        if response == "offline":
            raise TimeoutError("controlled offline read")
        if response == "revoked":
            raise CloudRuntimeAuthError("controlled revoked session", code="session_revoked")
        return snapshot

    prepared = []
    def prepare(value, *, cancelled):
        assert release_grid.wait(10)
        prepared.append(value)
        return value

    worker = CloudSnapshotWorker(state=SimpleNamespace(load=load), runtime=runtime, scope=scope, generation=1,
                                 prepare_snapshot=prepare, grouped_flow_preview=True)
    signals = []
    worker.loaded.connect(lambda *_: signals.append("loaded"))
    worker.last_known.connect(lambda *_: signals.append("preview"))
    worker.failed.connect(lambda *_: signals.append("failed"))
    worker.start()
    try:
        assert entered.wait(5)
        if response == "stalled":
            release_grid.set()
            assert _wait_until(qapp, lambda: signals == ["preview"])
        finish_manifest.set()
        assert waiting_for_grid.wait(5)
        release_grid.set()
        assert _wait_until(qapp, lambda: "loaded" in signals or "failed" in signals)
        assert signals == {"immediate": ["loaded"], "stalled": ["preview", "loaded"],
                           "offline": ["preview", "failed"], "revoked": ["failed"]}[response]
        assert prepared == [snapshot]
    finally:
        release_grid.set()
        finish_manifest.set()
        assert worker.wait(10000)

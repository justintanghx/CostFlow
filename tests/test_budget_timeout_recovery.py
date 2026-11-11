"""Lost budget replies recover one original preview, never a second import."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from costflow.services import raw_file_import_client as raw
from tests.test_budget_validating_resume import READY, VALIDATING
from tests.test_budget_validating_resume import harness as harness


def test_network_loss_during_lookup_recovers_without_resetting_deadline(harness):
    h = harness
    h.replies.extend([TimeoutError("upload reply lost"), TimeoutError("lookup reply lost"), READY])
    lifecycle = h.begin()
    original = dict(h.stored)
    assert lifecycle.preview() == READY
    assert h.clock.now == 2
    assert h.stored == original and h.events == []
    assert [c["path"] for c in h.calls] == ["/imports/files"] + ["/imports/files/resume"] * 2
    assert len({(c["key"], c["revision"]) for c in h.calls}) == 1
    assert all(c["body"] == b"{}" for c in h.calls[1:])


def test_persistent_network_loss_is_bounded_and_same_worker_only_resumes(harness):
    h = harness
    h.replies.extend([TimeoutError("offline")] * 3)
    lifecycle = h.begin()
    original = dict(h.stored)
    with pytest.raises(raw.RawImportFailed) as caught:
        lifecycle.preview()
    assert caught.value.code == "preview_result_pending" and caught.value.retryable
    assert caught.value.operation_id and caught.value.diagnostics_id
    assert h.clock.now == 3 and lifecycle._worker.preview_outcome_unknown
    assert h.stored == original and h.events == []
    h.replies.append(READY)
    assert lifecycle.preview() == READY
    assert [c["path"] for c in h.calls] == ["/imports/files"] + ["/imports/files/resume"] * 3
    assert len({(c["key"], c["revision"]) for c in h.calls}) == 1


def test_existing_identity_lookup_timeout_does_not_upload(harness):
    h = harness
    lifecycle = h.begin()
    lifecycle._worker._resume_existing = True
    h.replies.extend([TimeoutError("lookup response lost"), READY])
    original = dict(h.stored)
    assert lifecycle.preview() == READY
    assert h.stored == original and h.events == []
    assert [c["path"] for c in h.calls] == ["/imports/files/resume"] * 2


def test_recovered_success_is_not_confirmed_again(harness):
    h = harness
    result = {"status": "succeeded", "run_id": "original", "business_changed": True}
    h.replies.extend([TimeoutError("lost original reply"), result])
    assert h.begin().preview() == result
    assert h.events == ["invalidate"] and set(h.stored.values()) == {""}
    assert [c["path"] for c in h.calls] == ["/imports/files", "/imports/files/resume"]


def test_qt_worker_waits_for_explicit_decision_after_recovered_preview(harness, qapp):
    from costflow.workers.business_api_source_import_worker import BusinessApiSourceImportWorker

    h = harness
    h.replies.extend([TimeoutError("upload reply lost"), READY,
                      {"status": "cancelled", "run_id": "budget-run"}])
    lifecycle = h.begin()
    original = dict(h.stored)
    worker = BusinessApiSourceImportWorker(lifecycle)
    previews, results, errors = [], [], []
    worker.preview_ready.connect(previews.append)
    worker.cancelled.connect(results.append)
    worker.confirmed.connect(results.append)
    worker.failed.connect(errors.append)
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while not previews and not errors and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert previews == [READY] and errors == [] and results == []
        assert h.stored == original and h.events == []
        assert [c["path"] for c in h.calls] == ["/imports/files", "/imports/files/resume"]
        worker.cancel_preview()
        assert worker.wait(1000)
        qapp.processEvents()
        assert results == [{"status": "cancelled", "run_id": "budget-run"}]
        assert errors == []
        assert h.calls[-1]["path"] == "/imports/files/budget-run/cancel"
    finally:
        if worker.isRunning():
            worker.cancel_preview()
            assert worker.wait(1000)


def test_cancel_network_recovery_keeps_original_identity(harness, monkeypatch):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)
    h.replies.append(TimeoutError("upload reply lost"))

    def cancel(_seconds):
        lifecycle.request_cancel()
        return True

    monkeypatch.setattr(lifecycle._worker._cancelled, "wait", cancel)
    with pytest.raises(raw.ImportCancelled):
        lifecycle.preview()
    assert h.stored == original and h.events == ["cancel_active"]
    assert [c["path"] for c in h.calls] == ["/imports/files"]


@pytest.mark.parametrize("reply", [
    (404, {"detail": {"code": "import_not_found"}}),
    (403, {"detail": {"code": "business_permission_denied"}}),
    {**VALIDATING, "recovery": "file_required", "file_hash": "0" * 64, "file_bytes": 1},
])
def test_network_recovery_never_uses_missing_or_denied_result_as_upload_permission(harness, reply):
    h = harness
    lifecycle = h.begin()
    original = dict(h.stored)
    h.replies.extend([TimeoutError("upload response lost"), reply])
    with pytest.raises(raw.RawImportFailed):
        lifecycle.preview()
    assert lifecycle._worker.preview_outcome_unknown
    assert h.stored == original and h.events == []
    assert [c["path"] for c in h.calls] == ["/imports/files", "/imports/files/resume"]


@pytest.mark.parametrize("completed", [0, 2])
@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("code", ["preview_result_pending", "preview_validating"])
def test_batch_controller_keeps_diagnostics_stops_and_renders_progress(monkeypatch, completed, language, code):
    from costflow.app.controllers import refresh
    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.services.budget_import_selection import BudgetImportBatchFailed
    from costflow.services.i18n import current_language, set_language, t

    error = raw.RawImportFailed("private payload must not reach UI", code=code,
        diagnostics_id="original-diagnostic", operation_id="original-operation", retryable=True)
    groups = [{"group": n} for n in range(4)]
    calls, refreshed = [], []

    def run_group(**kwargs):
        calls.append(kwargs["budget_choice"])
        return ("confirmed", {"rows_imported": 1}) if len(calls) <= completed else ("failed", error)

    owner = SimpleNamespace(
        _v2_choose_budget_import=lambda _path: (groups, "", lambda: True, [None] * 4),
        _v2_run_business_import_file_lifecycle=run_group,
        _v2_refresh_after_business_import=refreshed.append,
    )
    status, failure = AnalysisMixin._v2_run_business_import_file_lifecycle(
        owner, adapter=object(), import_type="project_budget", file_path="synthetic.xlsx", title="Budget")
    assert status == "failed" and isinstance(failure, BudgetImportBatchFailed)
    assert calls == groups[:completed + 1]
    assert refreshed == (["project_budget"] if completed else [])
    assert failure.completed_groups == completed and failure.total_groups == 4
    assert failure.retryable and failure.code == error.code
    assert failure.diagnostics_id == error.diagnostics_id and failure.operation_id == error.operation_id
    monkeypatch.setattr(refresh, "safe_error_detail", lambda *_a, **_k: "")
    previous = current_language()
    try:
        set_language(language)
        facts = refresh._source_import_failure_facts(failure)
        text = refresh._render_source_import_failure(facts)
        assert t("import.failed.budget_pending") in text
        assert t("import.failed.budget_batch").format(completed=completed, total=4, stopped=completed + 1) in text
        assert "original-diagnostic" in text and "original-operation" in text
        assert "private payload" not in text and "RuntimeError" not in text
    finally:
        set_language(previous)


@pytest.mark.parametrize("language", ["en", "zh"])
def test_non_budget_validating_keeps_generic_failure_message(monkeypatch, language):
    from costflow.app.controllers import refresh
    from costflow.services.i18n import current_language, set_language, t

    error = raw.RawImportFailed("private non-budget preview", code="preview_validating",
        diagnostics_id="source-diagnostic", operation_id="source-operation", retryable=True)
    monkeypatch.setattr(refresh, "safe_error_detail", lambda *_a, **_k: "")
    previous = current_language()
    try:
        set_language(language)
        text = refresh._render_source_import_failure(refresh._source_import_failure_facts(error))
        assert t("import.failed.lifecycle") in text
        assert t("import.failed.budget_pending") not in text
        assert t("import.failed.budget_batch").format(completed=0, total=1, stopped=1) not in text
        assert "preview_validating" in text
        assert "source-diagnostic" in text and "source-operation" in text
        assert "private non-budget preview" not in text
    finally:
        set_language(previous)


def test_real_http_slow_budget_preview_recovers_after_read_timeout(tmp_path, monkeypatch):
    """The actual HTTPX socket times out after upload; only resume crosses it again."""
    calls = []
    ready = threading.Event()
    uploaded = threading.Event()
    body = b"synthetic workbook bytes"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = bytearray()
            if self.headers.get("Transfer-Encoding") == "chunked":
                while (size := int(self.rfile.readline().strip(), 16)):
                    payload.extend(self.rfile.read(size))
                    assert self.rfile.read(2) == b"\r\n"
                assert self.rfile.readline() == b"\r\n"
            else:
                payload.extend(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            calls.append((self.path, self.headers["Idempotency-Key"], bytes(payload)))
            if self.path == "/imports/files":
                uploaded.set()
                time.sleep(0.25)
                ready.set()
            else:
                assert self.path == "/imports/files/resume"
            response = json.dumps(READY if ready.is_set() else VALIDATING).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    path = tmp_path / "synthetic.xlsx"
    path.write_bytes(body)
    monkeypatch.setattr(raw, "_BUDGET_PREVIEW_WAIT_SECONDS", 2.0)
    monkeypatch.setattr(raw, "_BUDGET_PREVIEW_POLL_SECONDS", 0.01)
    client = raw.RawFileImportClient(base_url=f"http://127.0.0.1:{server.server_port}",
        token_provider=lambda: "synthetic", transport=raw.HttpxRawImportTransport(), timeout_seconds=0.06)
    request = raw.RawImportRequest(import_type="project_budget", file_path=str(path), org_id="org",
        actor_session_id="synthetic", idempotency_key="original-budget-key", base_revision=7)
    try:
        assert raw.RawFileImportWorker(client, request).preview() == READY
        assert uploaded.is_set() and ready.is_set()
        assert calls[0] == ("/imports/files", "original-budget-key", body)
        assert len(calls) > 1
        assert all(c == ("/imports/files/resume", "original-budget-key", b"{}") for c in calls[1:])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()

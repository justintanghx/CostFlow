"""Actual checked GUI entry and Playwright worker against task-owned HTTP files."""
import hashlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from costflow.constants import SAVE_MODE_SUPPLIER
from costflow.integrations.download import DownloadWorker
from tests.test_cloud_download_controls import prepare


@pytest.fixture
def source_http():
    state = {"collision": True, "requests": [], "page_seen": threading.Event()}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append(self.path)
            if self.path == "/document":
                body = b'<html><body><a href="/one" download>Download</a><br><a href="/two" download>Download</a></body></html>'
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                state["page_seen"].set()
            elif self.path in {"/one", "/two"}:
                body = b"first genuine attachment" if self.path == "/one" else b"second genuine attachment"
                filename = ("same.txt" if state["collision"] else "resolved.txt") if self.path == "/one" else "good.txt"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            else:
                body = b"missing"
                self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/document", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert not thread.is_alive()


def _prepare(window, qapp, monkeypatch, tmp_path, url):
    import costflow.app.controllers.download_controller as controller
    import costflow.integrations.download as download
    from costflow.services.download_selection import build_download_tasks

    grid, rows, _controlled, messages = prepare(window, qapp, monkeypatch, tmp_path)
    workers = []
    monkeypatch.setattr(download, "chrome_profile_dir", lambda: str(tmp_path / "browser-profile"))
    def factory(*args):
        worker = DownloadWorker(*args)
        workers.append(worker)
        return worker
    monkeypatch.setattr(controller, "DownloadWorker", factory)
    for row, vendor in zip(rows, ("Acme/A", "Acme:A"), strict=True):
        row.cells.update(flow_url=url, attachment_count="2")
        row.raw_cells.update(payee="Raw Original Payee", recognized_vendor_name=vendor)
    grid.set_rows(rows)
    window._v2_bind_download_scope(grid, window._v2_cloud_snapshot, complete=True)
    window.cmb_save_mode.setCurrentIndex(window.cmb_save_mode.findData(SAVE_MODE_SUPPLIER))
    window.chk_show_browser.setChecked(False)
    window._v2_open_download_panel()
    grid.select_all_download_rows(True)
    window.check_ready()
    context, error = window._v2_checked_download_context(grid)
    assert not error
    tasks, rejected = build_download_tasks(context.rows, SAVE_MODE_SUPPLIER, str(tmp_path))
    assert not rejected and len(tasks) == 1
    assert len(tasks[0]["target_dirs"]) == 2
    return rows, tasks, workers, messages


def _wait(qapp, predicate, seconds=180):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(.02)
    pytest.fail("real download worker did not reach its terminal")


def test_real_download_collision_partial_failure_and_user_retry_preserve_destinations(
    loaded_window, qapp, monkeypatch, tmp_path, source_http, record_property
):
    url, source = source_http
    w = loaded_window
    rows, planned, workers, _messages = _prepare(w, qapp, monkeypatch, tmp_path, url)
    destinations = [Path(p) for p in planned[0]["target_dirs"]]
    assert destinations[0] != destinations[1]
    assert all(p.is_relative_to(tmp_path) and "Raw Original" not in str(p) for p in destinations)
    destinations[0].mkdir(parents=True)
    collision = destinations[0] / "same.txt"
    collision.write_bytes(b"pre-existing different content")
    protected = hashlib.sha256(collision.read_bytes()).hexdigest()
    try:
        w.btn_start.click()
        assert len(workers) == 1 and w.download_active
        _wait(qapp, lambda: not w.download_active)
        first = workers[0]
        assert first.failed_tasks == 1, "a filename collision is not a verified successful download"
        assert w.btn_retry_failed.isEnabled()
        good = destinations[0] / "good.txt"
        assert good.read_bytes() == b"second genuine attachment"
        assert hashlib.sha256(collision.read_bytes()).hexdigest() == protected
        original_dirs = list(first.task_data[0]["target_dirs"])
        # The user explicitly retries after the source fixes the conflicting name.
        source["collision"] = False
        w.save_dir = str(tmp_path / "later-selection")
        for row in rows:
            row.raw_cells["recognized_vendor_name"] = "Later Vendor"
        w.btn_retry_failed.click()
        assert len(workers) == 2
        assert workers[-1].task_data[0]["target_dirs"] == original_dirs
        _wait(qapp, lambda: not w.download_active)
        assert workers[-1].failed_tasks == 0
        assert not w.btn_retry_failed.isEnabled()
        for destination in destinations:
            assert (destination / "good.txt").read_bytes() == b"second genuine attachment"
            assert (destination / "resolved.txt").read_bytes() == b"first genuine attachment"
        assert hashlib.sha256(collision.read_bytes()).hexdigest() == protected
        assert not (destinations[1] / "same.txt").exists(), "unrelated existing files must not be archived"
        assert not (tmp_path / "later-selection").exists()
        assert "/one" in source["requests"] and "/two" in source["requests"]
        record_property("download_terminal", {"worker": "real Playwright Chromium", "destinations": 2,
            "requests": source["requests"], "preserved_collision_sha256": protected})
    finally:
        for worker in workers:
            worker.stop()
            assert worker.wait(10000)


def test_real_download_user_cancel_drains_worker_without_success(loaded_window, qapp, monkeypatch, tmp_path, source_http):
    url, source = source_http
    w = loaded_window
    _rows, _planned, workers, _ = _prepare(w, qapp, monkeypatch, tmp_path, url)
    try:
        w.btn_start.click()
        _wait(qapp, source["page_seen"].is_set)
        w.btn_cancel.click()
        _wait(qapp, lambda: not w.download_active)
        assert w._v2_download_state()["phase"] == "cancelled"
        assert workers[0].completed_tasks == 0
        assert not w.btn_retry_failed.isEnabled()
        assert "/one" not in source["requests"] and "/two" not in source["requests"]
    finally:
        for worker in workers:
            worker.stop()
            assert worker.wait(10000)


@pytest.mark.parametrize("filename", ["../escape.txt", "..\\escape.txt", "CON", "bad:name.txt", "trailing.txt."])
def test_attachment_save_rejects_unsafe_filenames(qapp, tmp_path, monkeypatch, filename):
    from types import SimpleNamespace

    monkeypatch.setattr("costflow.integrations.download.chrome_profile_dir", lambda: str(tmp_path / "profile"))
    worker = DownloadWorker([], str(tmp_path))
    download = SimpleNamespace(suggested_filename=filename,
        path=lambda: pytest.fail("unsafe filenames must be rejected before reading a download"))
    with pytest.raises(ValueError, match="safe local filename"):
        worker.safe_save_download(download, str(tmp_path))


def test_native_download_uses_fresh_grant_without_browser_and_keeps_no_url(qapp, tmp_path, monkeypatch):
    import httpx

    from costflow.integrations.native_attachments import approval_link

    monkeypatch.setattr("costflow.integrations.download.chrome_profile_dir", lambda: str(tmp_path / "profile"))
    monkeypatch.setattr("costflow.integrations.download.sync_playwright", lambda: pytest.fail("no browser needed"))
    original = httpx.Client
    content = b"Example document"
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=content, headers={"Content-Type": "application/pdf"}))
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(transport=transport, **kw))
    destination = tmp_path / "out"
    task = dict(link=approval_link("00000000-0000-0000-0000-000000000045"), row_idx=0,
                process_id="P1", source_type="Lark", target_dirs=[str(destination)], attachment_count=1)
    worker = DownloadWorker([task], str(tmp_path))
    worker.resolve_approval_files = lambda t: [
        {"name": "bill.pdf", "url": "https://lf16-approval-file-sign.larksuitecdn.com/f/doc?x-signature=test&x-expires=200"}]
    worker.run()
    assert worker.completed_tasks == 1 and not worker.failed_tasks
    assert (destination / "P1-01-bill.pdf").read_bytes() == content
    assert "x-signature" not in str(task)


def test_attachment_exclusive_create_preserves_a_file_created_during_save(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("costflow.integrations.download.chrome_profile_dir", lambda: str(tmp_path / "profile"))
    worker = DownloadWorker([], str(tmp_path))
    received = tmp_path / "received"
    received.write_bytes(b"downloaded content")
    target = tmp_path / "file.txt"
    original_open = Path.open
    def collide(path, mode="r", *args, **kwargs):
        if path == target and mode == "xb":
            with original_open(target, "wb") as owner:
                owner.write(b"concurrent owner content")
        return original_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, "open", collide)
    with pytest.raises(FileExistsError):
        worker.safe_save_download(SimpleNamespace(suggested_filename="file.txt", path=lambda: received), str(tmp_path))
    assert target.read_bytes() == b"concurrent owner content"

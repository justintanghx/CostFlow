import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMessageBox

from costflow.views.grid_columns import ViewMode
from tests.test_cloud_view_authority import _envelope, _Runtime, _Scope, _wait_until
from tests.test_download_selection import _grid_row


class ControlledDownload(QObject):
    """Browser boundary; thread completion is deliberately later than stop."""

    update_task_status = pyqtSignal(int, object)
    update_file_count = pyqtSignal(int, int)
    update_actual_count = pyqtSignal(int, int)
    update_validation = pyqtSignal(int, object)
    update_task_progress = pyqtSignal(int, int, int)
    update_global_stats = pyqtSignal(int, int, int, int, int, float)
    log_msg = pyqtSignal(object)
    require_login_signal = pyqtSignal()
    finished = pyqtSignal()

    def __init__(self, tasks, directory, show_browser=False):
        super().__init__()
        self.task_data = tasks
        self.save_base_dir = directory
        self.show_browser = show_browser
        self.failed_tasks = self.completed_tasks = self.skipped_tasks = 0
        self.running = self.paused = False

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self):
        self.stopped = True

    def finish(self):
        self.running = False
        self.finished.emit()


def prepare(window, qapp, monkeypatch, tmp_path):
    import costflow.app.controllers.download_controller as controller

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org",
        project_id="project", authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window._v2_cloud_workers))
    grid = window._v2_dyn_grid
    rows = [_grid_row(0), _grid_row(1)]
    grid.set_rows(rows)
    window._v2_bind_download_scope(grid, window._v2_cloud_snapshot, complete=True)
    window.filtered_records = []
    window._download_records_by_id = {}
    window.save_dir = str(tmp_path)
    messages, workers = [], []
    for name in ("warning", "information"):
        monkeypatch.setattr(QMessageBox, name, lambda _w, _t, msg: messages.append(msg))
    def factory(*args):
        worker = ControlledDownload(*args)
        workers.append(worker)
        return worker
    monkeypatch.setattr(controller, "DownloadWorker", factory)
    monkeypatch.setattr(window, "_v2_permission_decision",
                        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("extra permission request")))
    window._v2_open_download_panel()
    qapp.processEvents()
    return grid, rows, workers, messages


def test_original_button_downloads_cloud_rows_without_local_records_or_permission_lease(
    loaded_window, qapp, monkeypatch, tmp_path
):
    window = loaded_window
    grid, rows, workers, messages = prepare(window, qapp, monkeypatch, tmp_path)
    grid.select_all_download_rows(False)
    grid.grid_model().download_selection.toggle(rows[1].row_id, True)
    window.check_ready()
    assert window.btn_start.isEnabled()
    window.btn_start.click()
    assert len(workers) == 1
    worker = workers[0]
    try:
        assert worker.save_base_dir == str(tmp_path)
        assert worker.task_data[0]["selected_row_ids"] == [rows[1].row_id]
        assert window.btn_pause.isEnabled()
        window.btn_pause.click()
        assert worker.paused
        window.btn_resume.click()
        assert not worker.paused
        worker.update_task_progress.emit(0, 1, 2)
        worker.update_task_status.emit(0, {"message_key": "download.task.waiting"})
        qapp.processEvents()
        assert "download_info" not in rows[0].cells
        assert "1/2" in rows[1].cells["download_info"]
        window.btn_cancel.click()
        assert window.download_active
        window.start_download_initial()
        assert len(workers) == 1
    finally:
        worker.finish()
    assert not window.download_active
    assert window._v2_download_state()["phase"] == "cancelled"
    assert not window.btn_retry_failed.isEnabled()


def test_local_download_survives_refilter_and_constructor_failure_releases_start(
    loaded_window, qapp, monkeypatch, tmp_path
):
    import costflow.app.controllers.download_controller as controller

    window = loaded_window
    _grid, _rows, workers, _messages = prepare(window, qapp, monkeypatch, tmp_path)
    window.start_download_initial()
    worker = workers[0]
    try:
        assert window.confirm_cancel_for_refilter()
        assert worker.running and not getattr(worker, "stopped", False)
        window.cancel_download(silent=True)
    finally:
        worker.finish()
    monkeypatch.setattr(controller, "DownloadWorker",
                        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("test startup failure")))
    window.start_download_initial()
    assert not window.download_active
    assert window.worker is None
    assert window.btn_start.isEnabled()
    assert window._v2_download_state()["phase"] == "failed"


@pytest.mark.parametrize("boundary", ["session", "account", "revoked", "stale"])
def test_local_start_rejects_old_selection_without_permission_requests(
    loaded_window, qapp, monkeypatch, tmp_path, boundary
):
    window = loaded_window
    _grid, _rows, workers, _messages = prepare(window, qapp, monkeypatch, tmp_path)
    if boundary == "session":
        window._v2_cloud_transport_epoch += 1
    elif boundary == "account":
        window._v2_cloud_account_id = "someone-else"
    elif boundary == "revoked":
        window._v2_cloud_session_loss_applied = True
    else:
        window._v2_cloud_showing_last_known = True
    window.start_download_initial()
    assert workers == []
    assert not window.download_active


def test_failed_download_retry_keeps_captured_destination_and_only_failed_tasks(
    loaded_window, qapp, monkeypatch, tmp_path
):
    window = loaded_window
    grid, rows, workers, _messages = prepare(window, qapp, monkeypatch, tmp_path)
    rows[1].cells["flow_url"] = "https://example.test/other-flow"
    grid.set_rows(rows)
    window._v2_open_download_panel()
    window.start_download_initial()
    first = workers[0]
    first.task_data[0]["_download_complete"] = True
    first.completed_tasks = first.failed_tasks = 1
    first.finish()
    assert window.btn_retry_failed.isEnabled()
    window.save_dir = str(tmp_path / "other")
    window.btn_retry_failed.click()
    assert len(workers) == 2
    retry = workers[1]
    try:
        assert len(retry.task_data) == 1
        assert retry.task_data[0]["selected_row_ids"] == [rows[1].row_id]
        assert retry.save_base_dir == str(tmp_path)
        prior = dict(rows[0].cells)
        first.update_task_progress.emit(0, 7, 9)
        assert rows[0].cells == prior
        retry.task_data[0]["_download_complete"] = True
        retry.completed_tasks = 1
    finally:
        retry.finish()
    assert not window.btn_retry_failed.isEnabled()


def test_partial_rows_need_explicit_checks_and_missing_path_does_not_open_dialog(
    loaded_window, qapp, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog

    window = loaded_window
    grid, rows, workers, _messages = prepare(window, qapp, monkeypatch, tmp_path)
    grid.set_download_mode(False)
    window._v2_bind_download_scope(grid, window._v2_cloud_snapshot, complete=False)
    window._v2_open_download_panel()
    assert grid.checked_download_rows() == []
    window.btn_download_all.click()
    assert grid.checked_download_rows() == []
    window.start_download_initial()
    assert not workers
    selection = grid.grid_model().download_selection
    selection.toggle(rows[1].row_id, True)
    window.save_dir = ""
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("duplicate path dialog")))
    window.start_download_initial()
    assert not workers
    window.save_dir = str(tmp_path)
    window.start_download_initial()
    assert len(workers) == 1
    window.cancel_download(silent=True)
    workers[0].finish()


@pytest.mark.parametrize("copies_first", [False, True])
def test_network_and_copy_retries_preserve_each_others_pending_tasks(
    loaded_window, qapp, monkeypatch, tmp_path, copies_first
):
    window = loaded_window
    grid, rows, workers, _messages = prepare(window, qapp, monkeypatch, tmp_path)
    rows[1].cells["flow_url"] = "https://example.test/other-flow"
    grid.set_rows(rows)
    window._v2_open_download_panel()
    window.start_download_initial()
    first = workers[0]
    network, copy = first.task_data
    copy.update(_download_complete=True, _copy_failures=[{"target": "original"}])
    first.failed_tasks = 1
    first.finish()
    window._v2_retry_authoritative_download(copies=copies_first)
    attempt = workers[-1]
    try:
        assert attempt.task_data == ([copy] if copies_first else [network])
        if copies_first:
            copy["_copy_failures"] = []
        else:
            network["_download_complete"] = True
    finally:
        attempt.finish()
    assert window.btn_retry_failed.isEnabled() == copies_first
    assert window.btn_retry_copies.isEnabled() != copies_first
    window._v2_retry_authoritative_download(copies=not copies_first)
    last = workers[-1]
    try:
        assert last is not attempt
        assert last.task_data == ([network] if copies_first else [copy])
        network["_download_complete"] = True
        copy["_copy_failures"] = []
    finally:
        last.finish()
    assert not window.btn_retry_failed.isEnabled()
    assert not window.btn_retry_copies.isEnabled()

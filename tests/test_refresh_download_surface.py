"""Source refresh/download status must be actionable without leaking raw failures."""

from PyQt6.QtCore import Qt

from costflow.app.controllers.download_controller import _download_event_text
from costflow.integrations.download import download_error_event


def test_download_status_is_structured_sanitized_and_retranslatable(
    monkeypatch, tmp_path,
    request,
):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    import costflow.services.error_guard as error_guard

    raw = "Lark 未登录: browser-secret-sentinel"
    monkeypatch.setattr(error_guard, "_log_dir", str(tmp_path))
    event = download_error_event(
        "download.task.failed",
        RuntimeError(raw),
        context="test.download",
        source="Lark",
    )
    assert event["severity"] == "error"
    assert event["diagnostics_id"]
    assert raw not in repr(event)

    set_language("zh")
    zh = _download_event_text(event)
    assert "Lark 下载未完成" in zh
    assert "诊断编号" in zh
    assert raw not in zh
    set_language("en")
    try:
        en = _download_event_text(event)
        assert "Lark download did not complete" in en
        assert "diagnostics ID" in en
        assert raw not in en
    finally:
        set_language(previous_language)


def test_download_dashboard_retranslates_from_semantic_state(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtWidgets import QLabel, QWidget

    from costflow.app.controllers.download_controller import DownloadMixin

    class _FakeWin(QWidget):
        MAX_AUTO_RETRIES = 4
        _v2_download_state = DownloadMixin._v2_download_state
        _v2_render_download_dashboard = DownloadMixin._v2_render_download_dashboard
        format_seconds = DownloadMixin.format_seconds

        def __init__(self):
            super().__init__()
            self.lbl_task_stats = QLabel(self)
            self.lbl_file_stats = QLabel(self)
            self.lbl_time_stats = QLabel(self)

    win = _FakeWin()
    state = win._v2_download_state()
    state.update(
        {
            "phase": "auto_retry_wait",
            "total_tasks": 3,
            "downloaded_tasks": 2,
            "remaining_tasks": 1,
            "succeeded_tasks": 1,
            "failed_tasks": 1,
            "skipped_tasks": 0,
            "succeeded_files": 7,
            "estimated_total_seconds": 30,
            "elapsed_seconds": 20,
            "remaining_seconds": 10,
            "retry_attempt": 2,
            "retry_max": 4,
            "retry_delay_seconds": 15,
        }
    )
    set_language("zh")
    win._v2_render_download_dashboard()
    assert "第 2/4 次自动重试" in win.lbl_task_stats.text()
    first = win.lbl_task_stats.text()
    win._v2_render_download_dashboard()
    assert win.lbl_task_stats.text() == first

    set_language("en")
    try:
        win._v2_render_download_dashboard()
        assert "Automatic retry 2/4" in win.lbl_task_stats.text()
        assert "7 succeeded" in win.lbl_file_stats.text()
        assert "00:00:20 elapsed" in win.lbl_time_stats.text()
    finally:
        set_language(previous_language)
        win.deleteLater()


def test_idle_and_active_download_rows_retranslate_from_semantic_state(qapp, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtWidgets import QWidget

    from costflow.app.controllers.download_controller import DownloadMixin

    class _Model:
        def __init__(self):
            self.updates = []

        def update_record(self, row, values):
            self.updates.append((row, dict(values)))

    class _FakeWin(QWidget):
        _v2_retranslate_download_rows = DownloadMixin._v2_retranslate_download_rows
        _v2_render_download_row_state = staticmethod(
            DownloadMixin._v2_render_download_row_state
        )

        def __init__(self):
            super().__init__()
            self._v2_dyn_grid = None
            self.active_tasks_by_row = {
                1: {"record_id": 2},
            }
            self._v2_download_status_by_record = {
                2: {
                    "scan_pending": False,
                    "actual": 1,
                    "expected": 1,
                    "status_event": {
                        "message_key": "download.task.complete",
                        "params": {
                            "source": "Lark",
                            "downloaded": 1,
                            "skipped": 0,
                            "failed": 0,
                        },
                    },
                    "validation_event": {
                        "message_key": "download.validation.match"
                    },
                    "progress_downloaded": 1,
                    "progress_total": 1,
                }
            }
            self.filtered_records = [
                {
                    "record_id": 1,
                    "_download_status_state": {
                        "scan_pending": True,
                        "status_event": {"message_key": "download.task.waiting"},
                        "validation_event": {
                            "message_key": "download.validation.waiting"
                        },
                    },
                },
                {"record_id": 2},
            ]
            self.table_model = _Model()

        def _v2_refresh_download_cells(self):
            pass

    win = _FakeWin()
    set_language("en")
    try:
        win._v2_retranslate_download_rows()
        assert win.filtered_records[0]["web_count_text"] == "Waiting for scan"
        assert win.filtered_records[0]["task_status_text"] == "Waiting"
        assert "Lark download complete" in win.filtered_records[1]["task_status_text"]
        assert win.filtered_records[1]["validation_text"] == "Counts match"
    finally:
        set_language(previous_language)
        win.deleteLater()


def test_record_table_status_colors_use_semantic_events_not_display_text(qapp):
    from costflow.views.app_widgets import RecordTableModel

    model = RecordTableModel()
    model.set_records(
        [
            {
                "name": "Business value containing 失败",
                "task_status_text": "Download complete",
                "_download_status_state": {
                    "status_event": {"message_key": "download.task.complete"}
                },
            },
            {
                "name": "Ordinary value",
                "task_status_text": "Download failed",
                "_download_status_state": {
                    "status_event": {
                        "message_key": "download.task.failed",
                        "severity": "error",
                    }
                },
            },
        ]
    )
    columns = {key: index for index, (key, _label) in enumerate(model.COLUMNS)}

    assert model.data(
        model.index(0, columns["name"]), Qt.ItemDataRole.ForegroundRole
    ) is None
    assert (
        model.data(
            model.index(0, columns["task_status_text"]),
            Qt.ItemDataRole.ForegroundRole,
        ).color().name()
        == "#188038"
    )
    assert (
        model.data(
            model.index(1, columns["task_status_text"]),
            Qt.ItemDataRole.ForegroundRole,
        ).color().name()
        == "#d93025"
    )


def test_refresh_failures_hide_raw_cause_and_retranslate(qapp, monkeypatch, tmp_path, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from PyQt6.QtWidgets import QLabel, QMessageBox, QWidget

    import costflow.services.error_guard as error_guard
    from costflow.app.controllers.refresh import RefreshMixin
    from costflow.constants import SOURCE_RAMP, SOURCE_SPEED_LARK

    details = []
    monkeypatch.setattr(error_guard, "_log_dir", str(tmp_path))
    monkeypatch.setattr(
        QMessageBox,
        "exec",
        lambda self, *a, **k: details.append(self.detailedText()) or 0,
    )

    class _FakeWin(RefreshMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.refresh_failures = []
            self.refresh_successes = []
            self.refresh_results = {}
            self.lbl_excel_status = QLabel(self)
            self.source_meta_calls = []

        def refresh_active(self):
            return False

        def restore_after_refresh(self):
            pass

        def _set_source_meta(self, source_key, **values):
            self.source_meta_calls.append((source_key, values))

    win = _FakeWin()
    set_language("zh")
    win._v2_record_source_refresh_failure(
        SOURCE_SPEED_LARK,
        RuntimeError("登录失效, 浏览器自动化连不上"),
    )
    win._v2_record_source_refresh_failure(SOURCE_RAMP, RuntimeError("网络超时"))
    win.finish_combined_refresh_if_ready()
    tip = win.lbl_excel_status.toolTip()
    assert "登录失效" not in tip
    assert "网络超时" not in tip
    assert "诊断编号" in tip
    assert details and "诊断编号" in details[-1]
    assert "浏览器自动化" not in details[-1]
    assert win.lbl_excel_status.text() == "数据源更新失败"
    assert all("登录失效" not in values["detail"] for _, values in win.source_meta_calls)

    set_language("en")
    try:
        win._v2_render_source_refresh_statuses()
        assert win.lbl_excel_status.text() == "Source update failed"
        assert "diagnostics ID" in win.lbl_excel_status.toolTip()
        assert "Speed Lark" in win.lbl_excel_status.toolTip()
        assert "登录失效" not in win.lbl_excel_status.toolTip()
    finally:
        set_language(previous_language)
    win.deleteLater()


def test_refresh_partial_failure_preserves_source_identity_not_raw_cause(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from PyQt6.QtWidgets import QLabel, QMessageBox, QWidget

    from costflow.app.controllers.refresh import RefreshMixin
    from costflow.constants import SOURCE_RAMP, SOURCE_SPEED_LARK

    monkeypatch.setattr(QMessageBox, "exec", lambda self, *a, **k: 0)

    class _FakeWin(RefreshMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.refresh_failures = [
                {
                    "source_key": SOURCE_RAMP,
                    "facts": {
                        "code": "provider_link_expired",
                        "diagnostics_id": "diag-ramp-403",
                        "operation_id": "",
                        "status": 403,
                    },
                }
            ]
            self.refresh_successes = [SOURCE_SPEED_LARK]
            self.lbl_excel_status = QLabel(self)

        def refresh_active(self):
            return False

        def restore_after_refresh(self):
            pass

    win = _FakeWin()
    win.finish_combined_refresh_if_ready()
    assert "链接已失效" not in win.lbl_excel_status.toolTip()
    assert "diag-ramp-403" in win.lbl_excel_status.toolTip()
    assert "Ramp" in win.lbl_excel_status.toolTip()
    assert "部分" in win.lbl_excel_status.text()
    win.deleteLater()

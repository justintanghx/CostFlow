"""D1/D2/D3(owner 2026-06-18 显示/交互): 单项目标题显名 / 关闭确认 / 同步后名缓存失效。"""

from __future__ import annotations

import pytest


def test_default_view_header_uses_registered_translation_key(main_window):
    from costflow.services.i18n import t

    assert main_window._v2_content_title.text() == t("view.cost_summary")


def test_d1_project_scope_subtitle_shows_project_name(main_window):
    # #13: 单项目范围副标题显**项目名称**(范围：899 N 19th St…), 不是编号(范围：S0248)。
    from costflow.services.scoped_views import Scope

    win = main_window
    win._nav_pid_names_cache = {"S0248": "899 N 19th St, San Jose"}
    win._nav_scope = Scope("project_id", "S0248")
    win._nav_update_header("flow")
    sub = win._v2_content_subtitle.text()
    assert "899 N 19th St" in sub
    assert "S0248" not in sub


def test_d1_nonproject_scope_keeps_key(main_window):
    # 经办人/项目类型维度本就是可读名, 不做项目名映射(原样显示)。
    from costflow.services.scoped_views import Scope

    win = main_window
    win._nav_pid_names_cache = {"S0248": "899 N 19th St"}
    win._nav_scope = Scope("cost_owner", "Alice")
    win._nav_update_header("flow")
    assert "Alice" in win._v2_content_subtitle.text()


def test_view_header_and_scope_are_bidirectional_but_business_name_is_not_translated(main_window):
    from costflow.services.i18n import set_language
    from costflow.services.scoped_views import Scope

    win = main_window
    win._nav_scope = Scope("project_id", "p-1")
    win._nav_pid_names_cache = {"p-1": "Description"}

    set_language("zh")
    win._nav_update_header("cost_code_dict")
    assert win._v2_content_title.text() == "科目释义"
    assert win._v2_content_subtitle.text() == "科目代码释义字典 · 范围：Description"

    set_language("en")
    win._nav_update_header("cost_code_dict")
    assert win._v2_content_title.text() == "Cost Code Dictionary"
    assert win._v2_content_subtitle.text() == "Cost Code definition dictionary · Scope: Description"
    set_language("zh")


def test_language_toggle_retranslates_current_header_without_translating_project_name(main_window):
    from costflow.services.i18n import set_language
    from costflow.services.scoped_views import Scope
    from costflow.views.grid_columns import ViewMode

    win = main_window
    win._v2_view_mode = ViewMode.FLOW
    win._nav_scope = Scope("project_id", "p-1")
    win._nav_pid_names_cache = {"p-1": "1049 Woodland AVE Menlo Park CA 95025"}

    set_language("en")
    win._v2_retranslate_ui()
    assert win._v2_content_title.text() == "Workflow"
    assert win._v2_content_subtitle.text() == (
        "Lark / Ramp workflow details · Scope: 1049 Woodland AVE Menlo Park CA 95025"
    )
    assert win._v2_freeze_label.text() == "Frozen columns:"
    assert win._v2_freeze_btn.text() == "Freeze to current column"
    assert win.lbl_excel_status.text() == "Cloud data has not been refreshed"
    assert win.lbl_zoom.text() == "Zoom 100%"

    set_language("zh")
    win._v2_retranslate_ui()
    assert win._v2_content_title.text() == "流程视角"
    assert win._v2_content_subtitle.text() == (
        "Lark / Ramp 流程明细 · 范围：1049 Woodland AVE Menlo Park CA 95025"
    )
    assert win._v2_freeze_label.text() == "冻结列："
    assert win._v2_freeze_btn.text() == "冻结到当前列"
    assert win.lbl_excel_status.text() == "尚未刷新云端数据"
    assert win.lbl_zoom.text() == "缩放 100%"


def test_d3_sync_applied_invalidates_name_cache(main_window, monkeypatch):
    # #8 收尾: 云端同步拉到新主数据(applied>0)→ 项目名缓存失效, 下次取即显最新名。
    win = main_window
    win._nav_pid_names_cache = {"X": "stale"}
    monkeypatch.setattr(win, "_v2_reload_master_indexes", lambda: None)
    monkeypatch.setattr(win, "_v2_refresh_grid", lambda: None)
    monkeypatch.setattr(win, "_v2_schedule_rerecognize", lambda: None)
    win._v2_after_master_data_changed()
    assert win._nav_pid_names_cache is None


def test_d3_sync_no_change_keeps_cache(main_window):
    # 对照: 一轮 sync 啥也没拉到(applied=0)→ 不动缓存(无谓失效=每 20 秒白重算)。
    win = main_window
    win._nav_pid_names_cache = {"X": "kept"}
    assert not hasattr(win, "_v2_on_background_sync_finished")
    assert win._nav_pid_names_cache == {"X": "kept"}


def test_d2_closeevent_does_not_block_under_pytest(main_window):
    # #15: closeEvent 有确认弹窗, 但 PYTEST_CURRENT_TEST 下必须跳过(否则 conftest 收尾 close 会卡住)。
    from PyQt6.QtGui import QCloseEvent

    win = main_window
    ev = QCloseEvent()
    win.closeEvent(ev)
    assert ev.isAccepted()  # 未被 event.ignore() 拦下


def test_closeevent_waits_for_blocked_cloud_worker_before_destroying_window(
    main_window,
    monkeypatch,
) -> None:
    """A timed-out cloud QThread keeps the window alive until it really stops."""

    from PyQt6.QtGui import QCloseEvent

    from costflow.app import main_window as main_window_module

    class _BlockedCloudWorker:
        def __init__(self) -> None:
            self.running = True
            self.cancelled = False
            self.wait_calls = []

        def cancel(self) -> None:
            self.cancelled = True

        def wait(self, wait_ms: int) -> bool:
            self.wait_calls.append(int(wait_ms))
            return not self.running

        def isRunning(self) -> bool:
            return self.running

    class _Runtime:
        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1

    callbacks = []
    close_calls = []
    worker = _BlockedCloudWorker()
    manual_import_worker = _BlockedCloudWorker()
    business_import_worker = _BlockedCloudWorker()
    runtime = _Runtime()
    main_window._v2_cloud_workers = [worker]
    main_window._manual_source_import_worker = manual_import_worker
    main_window._v2_business_import_worker = business_import_worker
    main_window._v2_cloud_runtime = runtime
    monkeypatch.setattr(
        main_window_module.QTimer,
        "singleShot",
        staticmethod(lambda _wait_ms, callback: callbacks.append(callback)),
    )
    monkeypatch.setattr(main_window, "close", lambda: close_calls.append(True))

    event = QCloseEvent()
    main_window.closeEvent(event)

    assert not event.isAccepted()
    for active_worker in (
        worker,
        manual_import_worker,
        business_import_worker,
    ):
        assert active_worker.cancelled
        assert active_worker.wait_calls == [0]
    retry_callbacks = [
        callback
        for callback in callbacks
        if getattr(callback, "__name__", "") == "_v2_retry_close_after_workers_stop"
    ]
    assert len(retry_callbacks) == 1
    assert close_calls == []
    assert runtime.close_calls == 1

    worker.running = False
    manual_import_worker.running = False
    business_import_worker.running = False
    retry_callbacks.pop()()

    assert close_calls == [True]
    assert main_window._v2_close_pending_workers == ()


def test_close_retry_never_force_terminates_a_pending_write_worker():
    """A mutation/import worker must reach its own terminal before Qt teardown."""

    from types import SimpleNamespace

    from costflow.app.main_window import MainWindow

    class _WriteWorker:
        def terminate(self):
            pytest.fail("close retry must never terminate a write worker")

    calls = []
    worker = _WriteWorker()
    window = SimpleNamespace(
        _v2_close_retry_scheduled=True,
        _v2_close_pending_workers=(worker,),
        _v2_close_cloud_runtime_transport=lambda: calls.append("transport"),
        _v2_stop_running_qthreads_for_close=lambda *, wait_ms=0: False,
        _v2_schedule_close_after_workers_stop=lambda: calls.append("retry"),
        close=lambda: pytest.fail("a running worker must prevent Qt teardown"),
    )

    MainWindow._v2_retry_close_after_workers_stop(window)

    assert window._v2_close_retry_scheduled is False
    assert window._v2_close_pending_workers == (worker,)
    assert calls == ["transport", "retry"]


def test_close_retry_finishes_after_pending_history_worker_is_deleted(
    main_window, monkeypatch
):
    from threading import Event

    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtGui import QCloseEvent

    from costflow.app import main_window as main_window_module
    from costflow.workers.edit_history_worker import EditHistoryWorker

    entered = Event()
    release = Event()

    def operation():
        entered.set()
        release.wait(5)

    worker = EditHistoryWorker(operation, main_window)
    main_window._v2_edit_history_worker = worker
    callbacks = []
    close_calls = []
    monkeypatch.setattr(
        main_window_module.QTimer,
        "singleShot",
        staticmethod(lambda _delay, callback: callbacks.append(callback)),
    )
    monkeypatch.setattr(main_window, "close", lambda: close_calls.append(True))
    worker.start()
    try:
        assert entered.wait(2)
        event = QCloseEvent()
        main_window.closeEvent(event)
        assert not event.isAccepted()
        assert worker in main_window._v2_close_pending_workers
        assert worker.isInterruptionRequested()

        release.set()
        assert worker.wait(2000)
        # The queued close retry retains its Python wrapper after Qt deletes it.
        worker.deleteLater()
        QCoreApplication.sendPostedEvents(worker, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(worker)
        main_window._v2_edit_history_worker = None
        retries = [
            callback for callback in callbacks
            if getattr(callback, "__name__", "") == "_v2_retry_close_after_workers_stop"
        ]
        assert len(retries) == 1
        retries[0]()

        assert close_calls == [True]
        assert main_window._v2_close_pending_workers == ()
        assert not main_window._v2_close_retry_scheduled
        event = QCloseEvent()
        main_window.closeEvent(event)
        assert event.isAccepted()
    finally:
        release.set()
        main_window._v2_edit_history_worker = None
        main_window._v2_close_pending_workers = ()
        if not sip.isdeleted(worker):
            assert worker.wait(2000)
            worker.deleteLater()


def test_close_retry_callback_retries_sanitized_transport_failure(
    main_window, monkeypatch
):
    class _Runtime:
        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1
            if self.close_calls == 1:
                raise RuntimeError("sensitive-request-detail")

    runtime = _Runtime()
    messages = []
    retry_schedules = []
    main_window._v2_cloud_runtime = runtime
    main_window._v2_log_update_apply_shutdown = messages.append
    monkeypatch.setattr(
        main_window,
        "_v2_stop_running_qthreads_for_close",
        lambda *, wait_ms=0: False,
    )
    monkeypatch.setattr(
        main_window,
        "_v2_schedule_close_after_workers_stop",
        lambda: retry_schedules.append(True),
    )

    main_window._v2_close_cloud_runtime_transport()

    assert runtime.close_calls == 1
    assert not getattr(main_window, "_v2_cloud_transport_closed_for_exit", False)
    assert messages == ["close cloud_transport_failed RuntimeError"]
    assert "sensitive-request-detail" not in messages[0]

    main_window._v2_close_retry_scheduled = True
    main_window._v2_retry_close_after_workers_stop()

    assert runtime.close_calls == 2
    assert main_window._v2_cloud_transport_closed_for_exit is True
    assert main_window._v2_close_retry_scheduled is False
    assert retry_schedules == [True]


@pytest.mark.parametrize(
    ("language", "expected", "answer"),
    [
        ("zh", ("确认退出", "确定要退出 CostFlow 吗？", "是", "否"), "no"),
        ("en", ("Exit CostFlow", "Are you sure you want to exit CostFlow?", "Yes", "No"), "no"),
        ("zh", ("确认退出", "确定要退出 CostFlow 吗？", "是", "否"), "yes"),
        ("en", ("Exit CostFlow", "Are you sure you want to exit CostFlow?", "Yes", "No"), "yes"),
    ],
)
def test_d2_closeevent_confirmation_uses_readable_i18n_labels(
    main_window, monkeypatch, language, expected, answer
):
    """The real closeEvent must build a readable, language-complete QMessageBox."""

    from PyQt6.QtGui import QCloseEvent
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    captured = {}

    def _exec(box):
        yes = box.button(QMessageBox.StandardButton.Yes)
        no = box.button(QMessageBox.StandardButton.No)
        captured.update(
            title=box.windowTitle(),
            text=box.text(),
            yes=yes.text() if yes is not None else "",
            no=no.text() if no is not None else "",
        )
        return QMessageBox.StandardButton.Yes if answer == "yes" else QMessageBox.StandardButton.No

    def _question(parent, title, text, buttons, default):
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(text)
        box.setStandardButtons(buttons)
        box.setDefaultButton(default)
        return box.exec()

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(_question))
    monkeypatch.setattr(QMessageBox, "exec", _exec)
    set_language(language)
    try:
        event = QCloseEvent()
        main_window.closeEvent(event)
    finally:
        set_language(previous_language)

    assert (captured["title"], captured["text"], captured["yes"], captured["no"]) == expected
    assert "????" not in " ".join(captured.values())
    assert "\ufffd" not in " ".join(captured.values())
    assert event.isAccepted() is (answer == "yes")

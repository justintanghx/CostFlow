"""Real update entry points must guard memory-only input before launch and exit."""

from __future__ import annotations

import copy
import os
import sys
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QMessageBox, QProgressDialog, QWidget

from costflow.app import main_window as window_module
from costflow.app.main_window import MainWindow
from costflow.services import update_apply, update_checker, velopack_bridge
from costflow.services.i18n import t

YES = QMessageBox.StandardButton.Yes
NO = QMessageBox.StandardButton.No
KEY = ("other-org", "other-account", "private-cell")


def _proposal(value="private-unsaved-input"):
    return {"context": {"proposed_value": value, "local_draft_save_failed": True}}


class _Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, *args):
        for callback in self.callbacks:
            callback(*args)


class _Window(QWidget):
    _v2_enter_readonly_old_version = MainWindow._v2_enter_readonly_old_version
    _v2_render_readonly_chrome = MainWindow._v2_render_readonly_chrome

    def __init__(self):
        super().__init__()
        self._v2_cloud_unsaved_edits = {}
        self._costflow_readonly_reason = None
        self.close_calls = 0

    def closeEvent(self, event):  # noqa: N802 - Qt callback
        self.close_calls += 1
        super().closeEvent(event)


@pytest.fixture(params=[("manual", True), ("forced", True), ("manual", False), ("forced", False)])
def update_entry(qapp, monkeypatch, request):
    phase, is_velopack = request.param
    window = _Window()
    events = []
    prompts = []
    answers = []
    timers = []
    workers = []
    warnings = []
    info = SimpleNamespace(current_version="2.0.0", min_supported_version="9.0.0")

    class Worker:
        def __init__(self, _info, _parent):
            self.progress = _Signal()
            self.finished = _Signal()
            self.failed = _Signal()
            self.is_velopack = is_velopack
            workers.append(self)

        def start(self):
            events.append("download")

    def choose(box):
        prompts.append((box.text(), box.informativeText(), box.defaultButton() == box.button(NO)))
        assert answers, "Unexpected unsaved-input confirmation"
        answer = answers.pop(0)
        return answer() if callable(answer) else answer

    def launch(*_args, **_kwargs):
        events.append("launch")

    def prepare(_phase):
        assert _phase == phase
        events.append("prepare")

    window._v2_prepare_for_update_apply = prepare
    monkeypatch.setattr(update_checker, "UpdateDownloadWorker", Worker)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(QMessageBox, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(_args))
    monkeypatch.setattr(QProgressDialog, "exec", lambda _self: 0)
    monkeypatch.setattr(velopack_bridge, "log_update_phase", lambda _message: None)
    monkeypatch.setattr(velopack_bridge, "vp_spawn_apply", launch)
    monkeypatch.setattr(update_apply, "stage_and_relaunch", launch)
    monkeypatch.setattr(update_apply, "current_install_dir", lambda: "synthetic-install")
    monkeypatch.setattr(update_apply, "current_exe_name", lambda: "synthetic.exe")
    monkeypatch.setattr(os, "_exit", lambda code: events.append(("exit", code)))
    monkeypatch.setattr(
        window_module, "QTimer", SimpleNamespace(singleShot=lambda delay, callback: timers.append((delay, callback)))
    )

    def start():
        method = MainWindow._v2_start_forced_update if phase == "forced" else MainWindow._v2_start_update_download
        method(window, info)
        return workers[-1]

    state = SimpleNamespace(
        window=window, phase=phase, events=events, prompts=prompts, answers=answers,
        timers=timers, start=start, warnings=warnings, is_velopack=is_velopack,
    )
    yield state
    window.deleteLater()
    qapp.processEvents()


def _assert_cancelled(state, expected_events):
    assert state.events == expected_events
    assert state.window.close_calls == 0
    if state.phase == "forced":
        assert state.window._v2_readonly_chrome_state == "version"
        assert "2.0.0" in state.window._costflow_readonly_reason
        assert "9.0.0" in state.window._costflow_readonly_reason
    else:
        assert state.window._costflow_readonly_reason is None


@pytest.mark.parametrize("during_download", [False, True])
def test_decline_before_apply_retains_input_without_prepare_launch_or_exit(update_entry, during_download):
    state = update_entry
    if not during_download:
        state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    worker = state.start()
    if during_download:
        state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    before = copy.deepcopy(state.window._v2_cloud_unsaved_edits)
    state.answers.append(NO)

    worker.finished.emit("synthetic-package")

    _assert_cancelled(state, ["download"])
    assert state.window._v2_cloud_unsaved_edits == before
    assert not state.timers
    assert state.prompts == [(t("close.confirm.text"), t("close.confirm.unsaved_input"), True)]
    assert "private-unsaved-input" not in state.prompts[0][1]
    assert "other-account" not in state.prompts[0][1]


@pytest.mark.parametrize("unsaved", [False, True])
def test_unchanged_input_requires_at_most_one_approval_and_preserves_existing_flow(update_entry, unsaved):
    state = update_entry
    if unsaved:
        state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
        state.answers.append(YES)
    before = copy.deepcopy(state.window._v2_cloud_unsaved_edits)
    state.start().finished.emit("synthetic-package")
    assert state.events == ["download", "prepare", "launch"]
    assert len(state.timers) == 1 and state.timers[0][0] == 3500

    state.timers[0][1]()

    assert state.events == ["download", "prepare", "launch", ("exit", 0)]
    assert len(state.prompts) == int(unsaved)
    assert state.window._v2_cloud_unsaved_edits == before


@pytest.mark.parametrize("change", ["added", "changed"])
def test_new_input_during_exit_dwell_requires_fresh_approval(update_entry, change):
    state = update_entry
    state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    state.answers.append(YES)
    state.start().finished.emit("synthetic-package")
    if change == "added":
        state.window._v2_cloud_unsaved_edits[("new-org", "new-account", "cell")] = _proposal("new-input")
    else:
        state.window._v2_cloud_unsaved_edits[KEY]["context"]["proposed_value"] = "new-input"
    before = copy.deepcopy(state.window._v2_cloud_unsaved_edits)
    state.answers.append(NO)

    state.timers[0][1]()

    # The already launched installer cannot be undone; cancellation only prevents exit.
    _assert_cancelled(state, ["download", "prepare", "launch"])
    assert len(state.prompts) == 2
    assert state.window._v2_cloud_unsaved_edits == before


def test_first_unsaved_input_during_dwell_cannot_exit_silently(update_entry):
    state = update_entry
    state.start().finished.emit("synthetic-package")
    state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    state.answers.append(NO)

    state.timers[0][1]()

    _assert_cancelled(state, ["download", "prepare", "launch"])
    assert len(state.prompts) == 1


def test_fresh_approval_for_new_input_allows_the_pending_exit(update_entry):
    state = update_entry
    state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    state.answers.append(YES)
    state.start().finished.emit("synthetic-package")
    state.window._v2_cloud_unsaved_edits[KEY]["context"]["proposed_value"] = "newer-input"
    state.answers.append(YES)

    state.timers[0][1]()

    assert state.events == ["download", "prepare", "launch", ("exit", 0)]
    assert len(state.prompts) == 2


def test_input_changed_inside_confirmation_is_not_covered_by_stale_yes(update_entry):
    state = update_entry
    state.window._v2_cloud_unsaved_edits[KEY] = _proposal()

    def replace_during_dialog():
        state.window._v2_cloud_unsaved_edits[KEY]["context"]["proposed_value"] = "newer-input"
        return YES

    state.answers.extend([replace_during_dialog, NO])
    state.start().finished.emit("synthetic-package")

    _assert_cancelled(state, ["download"])
    assert len(state.prompts) == 2
    assert state.window._v2_cloud_unsaved_edits[KEY]["context"]["proposed_value"] == "newer-input"


def test_input_arriving_during_preparation_is_checked_before_installer_launch(update_entry):
    state = update_entry

    def prepare(_phase):
        state.events.append("prepare")
        state.window._v2_cloud_unsaved_edits[KEY] = _proposal()

    state.window._v2_prepare_for_update_apply = prepare
    state.answers.append(NO)
    state.start().finished.emit("synthetic-package")

    _assert_cancelled(state, ["download", "prepare"])
    assert len(state.prompts) == 1
    assert not state.timers


def test_removed_approved_input_does_not_ask_again(update_entry):
    state = update_entry
    state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    state.window._v2_cloud_unsaved_edits[("org", "account", "cell")] = _proposal("second")
    state.answers.append(YES)
    state.start().finished.emit("synthetic-package")
    state.window._v2_cloud_unsaved_edits.pop(KEY)

    state.timers[0][1]()

    assert state.events[-1] == ("exit", 0)
    assert len(state.prompts) == 1


def test_installer_failure_keeps_existing_failure_and_forced_version_fence(update_entry, monkeypatch):
    state = update_entry

    def fail(*_args, **_kwargs):
        state.events.append("launch-failed")
        raise RuntimeError("synthetic-launch-failure")

    monkeypatch.setattr(velopack_bridge, "vp_spawn_apply", fail)
    monkeypatch.setattr(update_apply, "stage_and_relaunch", fail)
    state.start().finished.emit("synthetic-package")

    _assert_cancelled(state, ["download", "prepare", "launch-failed"])
    assert not state.timers and state.warnings


def test_download_failure_does_not_prepare_or_discard_memory(update_entry):
    state = update_entry
    state.window._v2_cloud_unsaved_edits[KEY] = _proposal()
    before = copy.deepcopy(state.window._v2_cloud_unsaved_edits)
    state.start().failed.emit({"reason_code": "integrity_failed"})

    _assert_cancelled(state, ["download"])
    assert state.window._v2_cloud_unsaved_edits == before
    assert state.warnings and not state.prompts and not state.timers


def test_manual_source_mode_still_refuses_packaged_update(qapp, monkeypatch):
    window = _Window()
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: messages.append(_args))
    try:
        MainWindow._v2_start_update_download(window, SimpleNamespace())
        assert not hasattr(window, "_costflow_update_worker")
        assert len(messages) == 1 and messages[0][2] == t("ui.update.packaged_only.message")
    finally:
        window.deleteLater()
        qapp.processEvents()

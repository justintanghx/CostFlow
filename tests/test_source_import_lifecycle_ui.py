from __future__ import annotations

import threading
import time

import pytest

from costflow.services.raw_file_import_client import RawImportFailed
from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_delta_qt_worker_uses_real_workbook_http_and_postgres(postgres_dsn, tmp_path, qapp, qtbot):
    from costflow.services.business_api_source_imports import BusinessApiSourceImportLifecycle
    from costflow.workers.business_api_source_import_worker import BusinessApiSourceImportWorker
    from tests.test_source_refresh_postgres import (
        test_source_inventory_http_requires_permission_and_valid_identity,
    )

    ui_thread = threading.get_ident()

    def run_worker(delta, calls):
        parsed_threads = []
        preview_method = delta.preview

        def observed_preview(**kwargs):
            parsed_threads.append(threading.get_ident())
            return preview_method(**kwargs)

        delta.preview = observed_preview
        invalidations, previews, results, errors = [], [], [], []
        lifecycle = BusinessApiSourceImportLifecycle(delta, invalidate_caches=lambda: invalidations.append(True))
        worker = BusinessApiSourceImportWorker(lifecycle)

        def decide(preview):
            from PyQt6.QtCore import Qt
            from PyQt6.QtWidgets import QDialog, QDialogButtonBox

            from costflow.app.controllers.refresh import format_source_import_preview

            assert threading.get_ident() == ui_thread
            assert calls == ["/source/inventory", "/source/delta?preview=true"] and invalidations == []
            dialog = SourceImportPreviewDialog(None, "Import", format_source_import_preview("Payment", preview))
            qtbot.addWidget(dialog)
            dialog.show()
            confirm = next(button for button in dialog.buttons.buttons()
                           if dialog.buttons.buttonRole(button) == QDialogButtonBox.ButtonRole.AcceptRole)
            qtbot.mouseClick(confirm, Qt.MouseButton.LeftButton)
            assert dialog.result() == QDialog.DialogCode.Accepted
            previews.append(preview)
            worker.confirm_preview()

        worker.preview_ready.connect(decide)
        worker.confirmed.connect(results.append)
        worker.failed.connect(errors.append)
        worker.start()
        try:
            qtbot.waitUntil(lambda: not worker.isRunning(), timeout=20000)
            qapp.processEvents()
            assert errors == [] and len(results) == len(previews) == 1
            assert parsed_threads and all(value != ui_thread for value in parsed_threads)
            assert invalidations == [True]
            return previews[0], results[0]
        finally:
            if worker.isRunning():
                worker.cancel()
            worker.wait(5000)

    test_source_inventory_http_requires_permission_and_valid_identity(postgres_dsn, tmp_path, worker_runner=run_worker)


class _Lifecycle:
    def __init__(self, *, failure: Exception | None = None, failure_stage: str = "") -> None:
        self.failure = failure
        self.failure_stage = failure_stage
        self.calls: list[tuple[str, int]] = []

    def preview(self, *, progress=None):
        self.calls.append(("preview", threading.get_ident()))
        if progress is not None:
            progress(4, 4)
        if self.failure_stage == "preview" and self.failure is not None:
            raise self.failure
        return {
            "run_id": "run-1",
            "preview_token": "preview-1",
            "status": "awaiting_confirmation",
            "report": {"rows": 4, "rows_skipped": 1},
        }

    def confirm(self):
        self.calls.append(("confirm", threading.get_ident()))
        if self.failure_stage == "confirm" and self.failure is not None:
            raise self.failure
        return {"ok": True, "revision": 8}

    def cancel_preview(self):
        self.calls.append(("cancel", threading.get_ident()))
        return {"run_id": "run-1", "status": "cancelled"}

    def request_cancel(self) -> None:
        self.calls.append(("cancel_upload", threading.get_ident()))


class _Adapter:
    def __init__(self, lifecycle: _Lifecycle) -> None:
        self.lifecycle = lifecycle
        self.calls: list[tuple[str, str, str, str]] = []

    def begin_import(
        self,
        *,
        source_key: str,
        file_path: str,
        source_detail: str = "",
        import_mode: str = "incremental",
        form_key: str = "",
    ):
        self.calls.append((source_key, file_path, import_mode, form_key))
        return self.lifecycle


def test_source_import_worker_resolves_lifecycle_factory_off_ui_thread(qapp) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    main_thread = threading.get_ident()
    lifecycle = _Lifecycle()
    factory_threads: list[int] = []

    def factory():
        factory_threads.append(threading.get_ident())
        return lifecycle

    worker = BusinessApiSourceImportWorker(factory)
    worker.preview_ready.connect(lambda _preview: worker.confirm_preview())
    worker.start()
    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert factory_threads and factory_threads[0] != main_thread
    assert [name for name, _thread_id in lifecycle.calls] == ["preview", "confirm"]
    assert {thread_id for _name, thread_id in lifecycle.calls} == set(factory_threads)


def test_source_import_worker_factory_failure_uses_existing_failed_signal(qapp) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    failure = RuntimeError("lifecycle factory failed")

    def factory():
        raise failure

    worker = BusinessApiSourceImportWorker(factory)
    failures: list[Exception] = []
    worker.failed.connect(failures.append)
    worker.start()
    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert failures == [failure]
    assert worker.failure is failure


def test_source_import_worker_requires_second_confirmation_for_resolved_ramp(
    qapp,
) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    resolution = {
        "ambiguity_id": "a" * 64,
        "pairs": [{"existing_record_key": "old", "incoming_index": 0}],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }

    class Lifecycle:
        def __init__(self) -> None:
            self.confirm_calls: list[list[dict]] = []

        def preview(self, *, progress=None):
            del progress
            return {
                "run_id": "run-1",
                "preview_token": "token-1",
                "status": "awaiting_confirmation",
                "report": {
                    "identity_reconciliation": {
                        "confirm_allowed": False,
                        "ambiguous_matches": [{"ambiguity_id": "a" * 64}],
                    }
                },
            }

        def confirm(self, *, ramp_resolutions=None):
            submitted = list(ramp_resolutions or [])
            self.confirm_calls.append(submitted)
            if submitted:
                return {
                    "run_id": "run-1",
                    "preview_token": "token-2",
                    "status": "awaiting_confirmation",
                    "report": {
                        "identity_reconciliation": {
                            "confirm_allowed": True,
                            "ambiguous_matches": [],
                            "manual_overlay_impacts": [
                                {
                                    "record_key": "old",
                                    "manual_rebase_plan": {
                                        "old_amount": "10.00",
                                        "new_amount": "20.00",
                                        "ratio": "2",
                                        "residual": "0.00",
                                        "residual_row_id": "leaf",
                                        "leaves": [
                                            {
                                                "row_id": "leaf",
                                                "old_amount": "10.00",
                                                "new_amount": "20.00",
                                            }
                                        ],
                                    },
                                }
                            ],
                        }
                    },
                }
            return {"status": "succeeded", "revision": 8}

        def cancel_preview(self):
            raise AssertionError("two-step confirm must not cancel")

        def cancel(self):
            raise AssertionError("two-step confirm must not cancel")

    lifecycle = Lifecycle()
    worker = BusinessApiSourceImportWorker(lifecycle)
    previews: list[dict] = []
    confirmed: list[dict] = []

    def on_preview(preview):
        previews.append(dict(preview))
        if len(previews) == 1:
            worker.confirm_preview([resolution])
            worker.confirm_preview(
                [
                    {
                        **resolution,
                        "ambiguity_id": "f" * 64,
                    }
                ]
            )
        else:
            reconciliation = preview["report"]["identity_reconciliation"]
            assert reconciliation["confirm_allowed"] is True
            assert reconciliation["manual_overlay_impacts"][0]["manual_rebase_plan"]["ratio"] == "2"
            worker.confirm_preview()

    worker.preview_ready.connect(on_preview)
    worker.confirmed.connect(lambda response: confirmed.append(dict(response)))
    worker.start()
    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert len(previews) == 2
    assert lifecycle.confirm_calls == [[resolution], []]
    assert confirmed == [{"status": "succeeded", "revision": 8}]


def test_source_import_worker_cancel_only_posts_nonblocking_cancel_request(
    qapp,
) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    class Lifecycle:
        def __init__(self) -> None:
            self.cancel_requested = False

        def request_cancel(self) -> None:
            self.cancel_requested = True

        def cancel(self) -> None:
            raise AssertionError("Qt close must not call an arbitrary synchronous cancel")

    lifecycle = Lifecycle()
    worker = BusinessApiSourceImportWorker(lifecycle)

    worker.cancel()

    assert lifecycle.cancel_requested is True
    assert worker._decisions.get_nowait() == "cancel"
    worker.deleteLater()
    qapp.processEvents()


def test_source_import_worker_close_cancel_unblocks_inflight_preview(
    qapp,
) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    main_thread = threading.get_ident()

    class Lifecycle:
        def __init__(self) -> None:
            self.preview_started = threading.Event()
            self.preview_release = threading.Event()
            self.calls: list[tuple[str, int]] = []

        def preview(self, *, progress=None):
            del progress
            self.calls.append(("preview", threading.get_ident()))
            self.preview_started.set()
            assert self.preview_release.wait(2)
            return {
                "run_id": "run-close",
                "preview_token": "preview-close",
                "status": "awaiting_confirmation",
            }

        def request_cancel(self) -> None:
            self.calls.append(("request_cancel", threading.get_ident()))
            self.preview_release.set()

        def cancel_preview(self):
            self.calls.append(("cancel_preview", threading.get_ident()))
            return {"run_id": "run-close", "status": "cancelled"}

    lifecycle = Lifecycle()
    worker = BusinessApiSourceImportWorker(lifecycle)
    previews = []
    cancelled = []
    failures = []
    worker.preview_ready.connect(lambda result: previews.append(dict(result)))
    worker.cancelled.connect(lambda result: cancelled.append(dict(result)))
    worker.failed.connect(lambda error: failures.append(error))
    worker.start()
    assert lifecycle.preview_started.wait(1)

    started = time.monotonic()
    worker.cancel()
    assert time.monotonic() - started < 0.2

    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert previews == []
    assert cancelled == []
    assert failures == []
    assert ("request_cancel", main_thread) in lifecycle.calls
    cancel_thread = next(
        thread_id for name, thread_id in lifecycle.calls if name == "cancel_preview"
    )
    assert cancel_thread != main_thread


def test_source_import_worker_user_cancel_is_observable_during_preview(qapp) -> None:
    from costflow.services.raw_file_import_client import ImportCancelled
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    class Lifecycle:
        def __init__(self) -> None:
            self.preview_started = threading.Event()
            self.preview_release = threading.Event()

        def preview(self, *, progress=None):
            del progress
            self.preview_started.set()
            assert self.preview_release.wait(2)
            raise ImportCancelled("preview cancelled")

        def request_cancel(self) -> None:
            self.preview_release.set()

        def cancel_preview(self):
            raise AssertionError("the raw preview identity was already cancelled")

    lifecycle = Lifecycle()
    worker = BusinessApiSourceImportWorker(lifecycle)
    cancelled = []
    failures = []
    worker.cancelled.connect(lambda result: cancelled.append(dict(result)))
    worker.failed.connect(failures.append)
    worker.start()
    assert lifecycle.preview_started.wait(1)

    worker.request_user_cancel()

    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert cancelled == [{"status": "cancelled", "stage": "preview"}]
    assert failures == []
    assert worker.close_cancel_requested is False


def test_source_import_worker_close_cancel_releases_preview_decision_wait(
    qapp,
) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    class Lifecycle(_Lifecycle):
        def __init__(self) -> None:
            super().__init__()
            self.preview_published = threading.Event()

        def preview(self, *, progress=None):
            result = super().preview(progress=progress)
            self.preview_published.set()
            return result

    lifecycle = Lifecycle()
    worker = BusinessApiSourceImportWorker(lifecycle)
    previews = []
    cancelled = []
    failures = []
    worker.preview_ready.connect(lambda result: previews.append(dict(result)))
    worker.cancelled.connect(lambda result: cancelled.append(dict(result)))
    worker.failed.connect(lambda error: failures.append(error))
    worker.start()
    assert lifecycle.preview_published.wait(1)

    worker.cancel()

    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert len(previews) <= 1
    assert cancelled == []
    assert failures == []
    assert [name for name, _thread_id in lifecycle.calls] == [
        "preview",
        "cancel_upload",
        "cancel",
    ]


def test_source_import_worker_close_cancel_suppresses_preview_cancel_exception(
    qapp,
) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    class Lifecycle:
        def __init__(self) -> None:
            self.preview_started = threading.Event()
            self.preview_release = threading.Event()

        def preview(self, *, progress=None):
            del progress
            self.preview_started.set()
            assert self.preview_release.wait(2)
            raise RuntimeError("upload cancelled")

        def request_cancel(self) -> None:
            self.preview_release.set()

        def cancel_preview(self):
            raise AssertionError("no preview token was produced")

    lifecycle = Lifecycle()
    worker = BusinessApiSourceImportWorker(lifecycle)
    previews = []
    confirmed = []
    cancelled = []
    failures = []
    worker.preview_ready.connect(previews.append)
    worker.confirmed.connect(confirmed.append)
    worker.cancelled.connect(cancelled.append)
    worker.failed.connect(failures.append)
    worker.start()
    assert lifecycle.preview_started.wait(1)

    worker.cancel()

    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert previews == []
    assert confirmed == []
    assert cancelled == []
    assert failures == []
    assert worker.failure is None


def test_source_import_worker_close_cancel_at_second_preview_handoff(
    qapp,
) -> None:
    from costflow.workers.business_api_source_import_worker import (
        BusinessApiSourceImportWorker,
    )

    class Lifecycle:
        def __init__(self) -> None:
            self.cancel_count = 0

        def preview(self, *, progress=None):
            del progress
            return {
                "run_id": "run-handoff",
                "preview_token": "token-1",
                "status": "awaiting_confirmation",
            }

        def confirm(self):
            return {
                "run_id": "run-handoff",
                "preview_token": "token-2",
                "status": "awaiting_confirmation",
            }

        def request_cancel(self) -> None:
            return None

        def cancel_preview(self):
            self.cancel_count += 1
            return {"run_id": "run-handoff", "status": "cancelled"}

    class HandoffWorker(BusinessApiSourceImportWorker):
        def _prepare_next_decision(self) -> None:
            self.cancel()
            super()._prepare_next_decision()

    lifecycle = Lifecycle()
    worker = HandoffWorker(lifecycle)
    previews = []
    terminal = []

    def confirm_first_preview(preview):
        previews.append(dict(preview))
        worker.confirm_preview()

    worker.preview_ready.connect(confirm_first_preview)
    worker.confirmed.connect(terminal.append)
    worker.cancelled.connect(terminal.append)
    worker.failed.connect(terminal.append)
    worker.start()

    deadline = time.monotonic() + 3
    while worker.isRunning() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    worker.wait(1000)
    qapp.processEvents()

    assert len(previews) == 1
    assert terminal == []
    assert lifecycle.cancel_count == 1
    assert not worker.isRunning()


def test_close_cancelled_source_import_signals_do_not_open_dialogs(
    loaded_window,
    monkeypatch,
) -> None:
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: QMessageBox.warning(*a, **kw))

    class Worker:
        close_cancel_requested = True

    worker = Worker()
    loaded_window._manual_source_import_worker = worker
    loaded_window._manual_source_import_terminal = False
    loaded_window._manual_source_import_result = None

    def forbid_dialog(*_args, **_kwargs):
        raise AssertionError("close-cancelled import must not publish a UI dialog")

    monkeypatch.setattr(QMessageBox, "question", staticmethod(forbid_dialog))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(forbid_dialog))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(forbid_dialog))

    loaded_window._on_manual_source_import_preview(worker, {"report": {}})
    loaded_window._on_manual_source_import_confirmed(worker, {"revision": 1})
    loaded_window._on_manual_source_import_cancelled(worker, {})
    loaded_window._on_manual_source_import_failed(worker, RuntimeError("cancelled"))

    assert loaded_window._manual_source_import_terminal is False
    assert loaded_window._manual_source_import_result is None


def _forbid_local_authority(monkeypatch) -> None:
    def explode(*_args, **_kwargs):
        raise AssertionError("manual raw import must not invoke local authority writes")

    monkeypatch.setattr("costflow.integrations.source_ingestion.ingest_source_artifact", explode)
    monkeypatch.setattr("costflow.db.FlowTransactionDAO", explode)
    monkeypatch.setattr("costflow.services.sync_engine.SyncEngine", explode)


def _select_file(monkeypatch, path) -> None:
    from PyQt6.QtWidgets import QFileDialog

    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *_args, **_kwargs: (str(path), "")),
    )


def _install_adapter(window, monkeypatch, adapter: _Adapter) -> None:
    monkeypatch.setattr(
        window,
        "_build_flow_source_import_adapter",
        lambda: (True, adapter, None),
    )


@pytest.mark.parametrize("form,headers,label", [
    ("other_ramp", "Cost Code ID, Cost Code", "Other Ramp"),
    ("construction_ramp", "Sage Intacct Cost Code ID, Sage Intacct Cost Code", "Construction Ramp"),
])
def test_ramp_missing_form_columns_have_safe_bilingual_recovery(form, headers, label):
    from costflow.app.controllers.refresh import (
        _render_source_import_failure,
        _source_import_failure_facts,
    )
    from costflow.services import i18n

    error = RawImportFailed(
        f"secure import failed with HTTP 400: Ramp form {form} is missing required identifying headers: {headers}",
        status=400, code="invalid_import_file", operation_id="op-columns", diagnostics_id="diag-columns",
    )
    facts = _source_import_failure_facts(error)
    language = i18n.current_language()
    try:
        for lang, hint in (("zh", "请核对文件与所选 Ramp 类型"), ("en", "Check the file and selected Ramp type")):
            i18n.set_language(lang)
            text = _render_source_import_failure(facts)
            assert hint in text
            expected_label = label if lang == "en" else {"other_ramp": "其他 Ramp", "construction_ramp": "施工 Ramp"}[form]
            assert expected_label in text and headers in text
            assert "invalid_import_file" in text and "diag-columns" in text and "op-columns" in text
            assert "400" in text
            assert "服务器未能完成" not in text and "server could not" not in text.lower()
    finally:
        i18n.set_language(language)


def test_ramp_form_column_hint_does_not_echo_unknown_server_details():
    from costflow.app.controllers.refresh import format_source_import_failure

    error = RawImportFailed(
        "secure import failed with HTTP 400: Ramp form other_ramp is missing required identifying headers: Cost Code, secret-payload",
        status=400, code="invalid_import_file", diagnostics_id="diag-unknown",
    )
    text = format_source_import_failure(error)
    assert "secret-payload" not in text and "Cost Code" not in text
    assert "invalid_import_file" in text and "diag-unknown" in text


def test_ramp_detection_failure_is_visible_before_upload(loaded_window, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.services import i18n
    from costflow.services.business_api_source_imports import BusinessApiFlowSourceImportAdapter

    path = tmp_path / "mixed.csv"
    path.write_text("Cost Code ID,Cost Code,Sage Intacct Cost Code ID,Sage Intacct Cost Code\n", encoding="utf-8")
    cloud = type("Cloud", (), {"session_id": lambda self: "form-detection-test"})()
    adapter = BusinessApiFlowSourceImportAdapter(loaded_window._costflow_db, cloud)
    _install_adapter(loaded_window, monkeypatch, adapter)
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_k: pytest.fail("must not ask for form"))
    monkeypatch.setattr(adapter, "_source_base_revision", lambda *_a: pytest.fail("invalid type must not reach API"))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    assert not loaded_window._import_source_artifact_manual("ramp", artifact_path=str(path), refresh_after=False)
    assert len(warnings) == 1
    assert i18n.t("import.failed.ramp_form_undetermined") in warnings[0]
    assert "ramp_form_undetermined" in warnings[0]


def test_source_import_setup_failure_is_bilingual_and_sanitized(
    loaded_window, monkeypatch, tmp_path
) -> None:
    from PyQt6.QtWidgets import QMessageBox

    from costflow.constants import SOURCE_SPEED_LARK
    from costflow.services import i18n

    artifact = tmp_path / "speed.xlsx"
    artifact.write_bytes(b"fixture")
    raw_sentinel = "raw-adapter-secret"
    warnings: list[str] = []
    monkeypatch.setattr(
        loaded_window,
        "_build_flow_source_import_adapter",
        lambda: (True, None, RuntimeError(raw_sentinel)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, message: warnings.append(message)),
    )

    original = i18n.current_language()
    try:
        for language, expected in (("zh", "云端导入初始化失败"), ("en", "Cloud import setup failed")):
            i18n.set_language(language)
            assert (
                loaded_window._import_source_artifact_manual(
                    SOURCE_SPEED_LARK,
                    artifact_path=str(artifact),
                    refresh_after=False,
                )
                is False
            )
            assert expected in warnings[-1]
            assert raw_sentinel not in warnings[-1]
            assert ("诊断编号" if language == "zh" else "diagnostics ID") in warnings[-1]
    finally:
        i18n.set_language(original)


def test_ambiguous_ramp_preview_is_cancelled_without_confirm_prompt(
    loaded_window, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services import i18n
    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: QMessageBox.warning(*a, **kw))

    class Worker:
        cancelled = 0

        def cancel_preview(self):
            self.cancelled += 1

    worker = Worker()
    loaded_window._manual_source_import_worker = worker
    loaded_window._manual_source_import_label = "Ramp"
    loaded_window._manual_source_import_source_key = "ramp"
    monkeypatch.setattr(
        loaded_window,
        "_choose_ramp_ambiguity_resolutions",
        lambda *_args, **_kwargs: None,
    )
    warnings = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(
            lambda _parent, title, text, *_args, **_kwargs: warnings.append((title, text))
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("blocked Ramp preview must not offer confirm")
            )
        ),
    )

    original_language = i18n.current_language()
    try:
        i18n.set_language("en")
        loaded_window._on_manual_source_import_preview(
            worker,
            {
                "run_id": "run-ambiguous",
                "report": {
                    "rows": 2,
                    "form_key": "other_ramp",
                    "identity_reconciliation": {
                        "confirm_allowed": False,
                        "counts": {"ambiguous": 1},
                        "ambiguous_matches": [{"reason": "duplicate_content_change"}],
                        "manual_overlay_impacts": [{"record_key": "ramp:manual"}],
                    },
                },
            },
        )
    finally:
        i18n.set_language(original_language)

    assert worker.cancelled == 1
    assert warnings and warnings[0][0] == "Ramp Import Blocked"
    assert "Ambiguous groups: 1" in warnings[0][1]
    assert "Manual-overlay impacts: 1" in warnings[0][1]


def test_non_ramp_reconciliation_preview_uses_normal_confirmation(
    loaded_window, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QMessageBox

    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: QMessageBox.warning(*a, **kw))

    class Worker:
        confirmed = 0

        def confirm_preview(self):
            self.confirmed += 1

        def cancel_preview(self):
            raise AssertionError("accepted Speed preview must not be cancelled")

    worker = Worker()
    loaded_window._manual_source_import_worker = worker
    loaded_window._manual_source_import_label = "Speed Lark"
    loaded_window._manual_source_import_source_key = "speed_lark"
    monkeypatch.setattr(
        loaded_window,
        "_choose_ramp_ambiguity_resolutions",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("non-Ramp preview must not enter Ramp resolution")
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes),
    )

    loaded_window._on_manual_source_import_preview(
        worker,
        {
            "run_id": "speed-preview",
            "report": {
                "rows": 1,
                "identity_reconciliation": {
                    "confirm_allowed": False,
                    "counts": {"new": 1},
                },
            },
        },
    )

    assert worker.confirmed == 1


def test_ramp_ambiguity_dialog_supports_pair_and_treat_as_new(loaded_window, monkeypatch) -> None:
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: QMessageBox.warning(*a, **kw))

    selected_indexes = iter((0, -1))
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(
            lambda _parent, _title, _prompt, options, *_args, **_kwargs: (
                options[next(selected_indexes)],
                True,
            )
        ),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes),
    )

    resolutions = loaded_window._choose_ramp_ambiguity_resolutions(
        {
            "ambiguous_matches": [
                {
                    "ambiguity_id": "a" * 64,
                    "existing_record_keys": ["old-a", "old-b"],
                    "incoming_indexes": [3, 7],
                }
            ]
        },
        preview_text="Ramp preview",
    )

    assert resolutions == [
        {
            "ambiguity_id": "a" * 64,
            "pairs": [
                {
                    "existing_record_key": "old-a",
                    "incoming_index": 3,
                }
            ],
            "as_new_incoming_indexes": [7],
            "retire_existing_record_keys": ["old-b"],
        }
    ]


def test_ramp_ambiguity_dialog_hides_forbidden_pair_and_shows_summaries(
    loaded_window, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: QMessageBox.warning(*a, **kw))

    prompts = []
    options_seen = []

    def choose(_parent, _title, prompt, options, *_args):
        prompts.append(prompt)
        options_seen.append(tuple(options))
        return options[-1], True

    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(choose))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes),
    )

    resolutions = loaded_window._choose_ramp_ambiguity_resolutions(
        {
            "ambiguous_matches": [
                {
                    "ambiguity_id": "c" * 64,
                    "reason": "manual_overlay_non_amount_change",
                    "existing_record_keys": ["old-manual"],
                    "incoming_indexes": [4],
                    "forbidden_pairs": [
                        {
                            "existing_record_key": "old-manual",
                            "incoming_index": 4,
                            "reason": ("manual_amount_tree_non_amount_change"),
                        }
                    ],
                    "existing_summaries": [
                        {
                            "record_key": "old-manual",
                            "project": "Old Project",
                            "memo": "Old memo",
                            "amount": "10.00",
                        }
                    ],
                    "incoming_summaries": [
                        {
                            "incoming_index": 4,
                            "project": "New Project",
                            "memo": "New memo",
                            "amount": "20.00",
                        }
                    ],
                }
            ]
        },
        preview_text="Ramp preview",
    )

    assert len(options_seen) == 1
    assert len(options_seen[0]) == 1
    assert "Old Project" in prompts[0]
    assert "New Project" in prompts[0]
    assert resolutions == [
        {
            "ambiguity_id": "c" * 64,
            "pairs": [],
            "as_new_incoming_indexes": [4],
            "retire_existing_record_keys": ["old-manual"],
        }
    ]


def test_ramp_preview_displays_manual_rebase_plan() -> None:
    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.services import i18n

    original_language = i18n.current_language()
    try:
        i18n.set_language("en")
        text = format_source_import_preview(
            "Ramp",
            {
                "run_id": "run-rebase",
                "report": {
                    "rows": 1,
                    "form_key": "other_ramp",
                    "identity_reconciliation": {
                        "confirm_allowed": True,
                        "counts": {"amount_only_change": 1},
                        "manual_overlay_impacts": [
                            {
                                "record_key": "ramp:stable",
                                "manual_rebase_plan": {
                                    "old_amount": "10.00",
                                    "new_amount": "20.00",
                                    "ratio": "2",
                                    "residual": "0.01",
                                    "residual_row_id": "leaf-b",
                                    "leaves": [
                                        {
                                            "row_id": "leaf-a",
                                            "old_amount": "4.00",
                                            "new_amount": "8.00",
                                        },
                                        {
                                            "row_id": "leaf-b",
                                            "old_amount": "6.00",
                                            "new_amount": "12.00",
                                        },
                                    ],
                                },
                            },
                        ],
                    },
                },
            },
        )
    finally:
        i18n.set_language(original_language)

    assert "ramp:stable: 10.00 → 20.00 (ratio 2)" in text
    assert "leaf-a: 4.00 → 8.00" in text
    assert "leaf-b: 6.00 → 12.00" in text
    assert "Residual 0.01 assigned to leaf-b" in text


def test_ramp_preview_summarizes_retirements_and_itemizes_manual_impacts() -> None:
    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.services import i18n

    original_language = i18n.current_language()
    try:
        i18n.set_language("en")
        text = format_source_import_preview(
            "Ramp",
            {
                "run_id": "run-retire",
                "report": {
                    "rows": 1,
                    "form_key": "other_ramp",
                    "identity_reconciliation": {
                        "confirm_allowed": True,
                        "counts": {"retire": 2},
                        "missing_record_keys": [
                            "ramp:retired-manual",
                            "ramp:retired-plain",
                        ],
                        "manual_overlay_impacts": [
                            {
                                "kind": "retire",
                                "record_key": "ramp:retired-manual",
                                "manual_overlay_hash": "a" * 64,
                                "manual_overlay_becomes_inactive": True,
                            },
                            {
                                "kind": "amount_only_change",
                                "record_key": "ramp:rebased",
                                "manual_overlay_hash": "b" * 64,
                                "manual_rebase_required": True,
                            },
                        ],
                    },
                },
            },
        )
    finally:
        i18n.set_language(original_language)

    assert "Rows retired in this form: 2" in text
    assert "ramp:retired-plain" not in text
    assert "manual overlay becomes inactive=yes" in text
    # A manually affected identity is still shown because it requires a user
    # decision; ordinary internal lifecycle keys remain diagnostics-only.
    assert "ramp:retired-manual" in text
    assert "ramp:rebased" in text
    assert "manual rebase required=yes" in text


def test_import_preview_critical_text_is_bilingual_without_translating_business_values() -> None:
    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.services import i18n

    payload = {
        "run_id": "run-bilingual",
        "report": {
            "rows": 1,
            "import_mode": "snapshot",
            "form_key": "other_ramp",
            "identity_reconciliation": {
                "confirm_allowed": True,
                "manual_overlay_impacts": [
                    {
                        "kind": "retire",
                        "record_key": "Company-Standard-Row-甲",
                        "manual_overlay_hash": "a" * 64,
                    }
                ],
            },
        },
    }
    original_language = i18n.current_language()
    try:
        i18n.set_language("zh")
        chinese = format_source_import_preview("Ramp", payload)
        i18n.set_language("en")
        english = format_source_import_preview("Ramp", payload)
    finally:
        i18n.set_language(original_language)

    assert "预览行数：1" in chinese
    assert "确认导入吗" in chinese
    assert "Rows in preview: 1" in english
    assert "Confirm this import" in english
    assert "导入模式：完整快照" in chinese
    assert "Ramp 表单：其他 Ramp" in chinese
    assert "Import mode: Complete snapshot" in english
    assert "Ramp form: Other Ramp" in english
    assert "other_ramp" not in chinese
    assert "other_ramp" not in english
    assert "Company-Standard-Row-甲" in chinese
    assert "Company-Standard-Row-甲" in english


def test_ramp_retire_only_preview_uses_one_total_confirmation(
    loaded_window,
    monkeypatch,
) -> None:
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: QMessageBox.warning(*a, **kw))

    class Worker:
        confirmed = 0
        cancelled = 0

        def confirm_preview(self):
            self.confirmed += 1

        def cancel_preview(self):
            self.cancelled += 1

    worker = Worker()
    loaded_window._manual_source_import_worker = worker
    loaded_window._manual_source_import_label = "Ramp"
    loaded_window._manual_source_import_source_key = "ramp"
    questions = []
    monkeypatch.setattr(
        QInputDialog,
        "getItem",
        staticmethod(
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("retire-only resolution has no row pairing dialog")
            )
        ),
    )

    def question(_parent, title, prompt, *_args, **_kwargs):
        questions.append((title, prompt))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))

    loaded_window._on_manual_source_import_preview(
        worker,
        {
            "run_id": "run-retire-only",
            "report": {
                "rows": 1,
                "form_key": "other_ramp",
                "identity_reconciliation": {
                    "confirm_allowed": True,
                    "counts": {"retire": 1},
                    "missing_record_keys": ["legacy-manual"],
                    "manual_overlay_impacts": [
                        {
                            "kind": "retire_legacy",
                            "record_key": "legacy-manual",
                            "manual_overlay_hash": "a" * 64,
                            "manual_overlay_becomes_inactive": True,
                        }
                    ],
                },
            },
        },
    )

    assert worker.confirmed == 1
    assert worker.cancelled == 0
    assert len(questions) == 1
    from costflow.services.i18n import t

    assert questions[0][0] == t("import.preview.confirm.title")
    assert "legacy-manual" in questions[0][1]


def test_resolved_ramp_preview_submits_bound_resolution_to_worker(
    loaded_window, monkeypatch
) -> None:
    from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("resolved preview must not prompt again")))
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("resolved preview must not warn")))

    resolution = {
        "ambiguity_id": "b" * 64,
        "pairs": [{"existing_record_key": "old", "incoming_index": 0}],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }

    class Worker:
        confirmed = None

        def confirm_preview(self, resolutions):
            self.confirmed = list(resolutions)

        def cancel_preview(self):
            raise AssertionError("resolved preview must not be cancelled")

    worker = Worker()
    loaded_window._manual_source_import_worker = worker
    loaded_window._manual_source_import_label = "Ramp"
    loaded_window._manual_source_import_source_key = "ramp"
    monkeypatch.setattr(
        loaded_window,
        "_choose_ramp_ambiguity_resolutions",
        lambda *_args, **_kwargs: [resolution],
    )

    loaded_window._on_manual_source_import_preview(
        worker,
        {
            "run_id": "run-resolved",
            "report": {
                "rows": 1,
                "form_key": "other_ramp",
                "identity_reconciliation": {
                    "confirm_allowed": False,
                    "ambiguous_matches": [
                        {
                            "ambiguity_id": "b" * 64,
                            "existing_record_keys": ["old"],
                            "incoming_indexes": [0],
                        }
                    ],
                },
            },
        },
    )

    assert worker.confirmed == [resolution]


@pytest.mark.parametrize("collected", [False, True])
def test_unchanged_source_import_updates_time_without_reloading_views(loaded_window, qapp, tmp_path, monkeypatch, collected):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services import business_api_read_models
    from costflow.services.i18n import t

    path = tmp_path / "unchanged.xlsx"
    path.write_bytes(b"xlsx")
    window = loaded_window
    lifecycle = _Lifecycle()
    original_confirm = lifecycle.confirm
    def confirm():
        return {**original_confirm(), "business_changed": False,
                "source_meta": {"source_key": "speed_lark", "status": "success", "updated_at": 1788600000}}
    monkeypatch.setattr(lifecycle, "confirm", confirm)
    _select_file(monkeypatch, path)
    _install_adapter(window, monkeypatch, _Adapter(lifecycle))
    _forbid_local_authority(monkeypatch)
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes)
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[2]))
    def forbid(*args, **kwargs):
        raise AssertionError("unchanged import must retain the visible shared data")
    for name in ("load_default_excel", "_start_business_api_flow_projection_refresh", "schedule_refresh_reload"):
        monkeypatch.setattr(window, name, forbid)
    window.source_meta = {}
    if collected:
        monkeypatch.setattr(business_api_read_models, "business_api_read_models_enabled", lambda db: True)
        for name in ("finish_combined_refresh_if_ready", "_start_next_lark_source_refresh"):
            monkeypatch.setattr(window, name, lambda: None)
        window.refresh_pending = {"speed_lark"}
        window.refresh_successes = []
        window.refresh_results = {}
        window.on_source_refresh_succeeded("speed_lark", str(path), str(path))
        assert window.refresh_successes == ["speed_lark"] and not window.refresh_pending
    else:
        assert window._import_source_artifact_manual("speed_lark", artifact_path=str(path))
        assert messages == [t("import.confirmed.unchanged")]
        assert window._manual_import_refreshed
    qapp.processEvents()
    assert window.source_meta["speed_lark"]["updated_at"] == 1788600000
    assert [name for name, _ in lifecycle.calls] == ["preview", "confirm"]
    assert window._manual_source_import_worker is None


@pytest.mark.parametrize("collected", [False, True])
def test_lark_conflicts_are_visible_without_unchanged_success(loaded_window, qapp, tmp_path, monkeypatch, collected):
    from PyQt6.QtWidgets import QMessageBox

    path = tmp_path / "conflicting.xlsx"
    path.write_bytes(b"fixture transport")
    lifecycle = _Lifecycle()
    original_confirm = lifecycle.confirm
    monkeypatch.setattr(lifecycle, "confirm", lambda: {**original_confirm(), "business_changed": collected,
        "source_conflicts": [{"request_no": "202503040006", "reason": "source_version_ambiguous"}],
        "source_meta": {"source_key": "speed_lark", "status": "conflict", "updated_at": 0}})
    _install_adapter(loaded_window, monkeypatch, _Adapter(lifecycle))
    _forbid_local_authority(monkeypatch)
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *_a, **_kw: QMessageBox.StandardButton.Yes)
    warnings, information = [], []
    monkeypatch.setattr(SourceImportPreviewDialog, "warning", lambda *_a: warnings.append(_a[-1]))
    monkeypatch.setattr(QMessageBox, "information", lambda *_a: information.append(_a[-1]))
    if collected:
        from costflow.services import business_api_read_models

        monkeypatch.setattr(business_api_read_models, "business_api_read_models_enabled", lambda _db: True)
        for name in ("finish_combined_refresh_if_ready", "_start_next_lark_source_refresh"):
            monkeypatch.setattr(loaded_window, name, lambda: None)
        publications = []
        monkeypatch.setattr(loaded_window, "_start_business_api_flow_projection_refresh", lambda: publications.append("authority"))
        monkeypatch.setattr(loaded_window, "schedule_refresh_reload", lambda: publications.append("reload"))
        loaded_window.refresh_pending = {"speed_lark"}
        loaded_window.refresh_successes, loaded_window.refresh_failures, loaded_window.refresh_results = [], [], {}
        loaded_window.on_source_refresh_succeeded("speed_lark", str(path), str(path))
        assert not loaded_window.refresh_successes and not loaded_window.refresh_pending
        assert loaded_window.refresh_results["speed_lark"][0] == "conflict"
        assert len(loaded_window.refresh_failures) == 1
        assert "202503040006" in loaded_window._v2_refresh_failure_detail()
        assert publications == ["authority", "reload"], "Accepted changes still require authoritative publication/display"
    else:
        assert loaded_window._import_source_artifact_manual("speed_lark", artifact_path=str(path))
    qapp.processEvents()
    assert len(warnings) == 1 and "202503040006" in warnings[0]
    assert information == []
    assert loaded_window.source_meta["speed_lark"]["status"] == "conflict"


def test_manual_source_button_runs_preview_confirm_off_ui_thread_then_refreshes(
    loaded_window, qapp, qtbot, tmp_path, monkeypatch
) -> None:
    from PyQt6.QtWidgets import (
        QDialogButtonBox,
        QMessageBox,
        QProgressDialog,
        QPushButton,
    )

    from costflow.constants import (
        SOURCE_PAYMENT_LARK,
        SOURCE_RAMP,
        SOURCE_SPEED_LARK,
    )
    from costflow.views.startup_dialog import StartupDialog

    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"xlsx")
    window = loaded_window
    lifecycle = _Lifecycle()
    adapter = _Adapter(lifecycle)
    ui_thread = threading.get_ident()
    prompts: list[tuple[int, str]] = []
    refreshes: list[tuple[str, int]] = []
    progress_events: list[tuple[str, object]] = []
    _select_file(monkeypatch, path)
    _install_adapter(window, monkeypatch, adapter)
    _forbid_local_authority(monkeypatch)

    def confirm_prompt(_parent, _title, text, *_args, **_kwargs):
        prompts.append((threading.get_ident(), text))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(confirm_prompt))
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *a, **kw: QMessageBox.question(*a, **kw))
    monkeypatch.setattr(
        QProgressDialog,
        "setObjectName",
        lambda _dialog, value: progress_events.append(("object_name", value)),
    )
    monkeypatch.setattr(
        window,
        "_on_manual_source_import_progress",
        lambda sent, total: progress_events.append(("progress", (sent, total))),
    )
    monkeypatch.setattr(
        window,
        "_v2_refresh_all_views",
        lambda: refreshes.append(("repaint", threading.get_ident())),
    )

    def authoritative_refresh(*, startup=False, **_kwargs):
        refreshes.append((f"load:{startup}", threading.get_ident()))
        window._v2_refresh_all_views()

    monkeypatch.setattr(window, "load_default_excel", authoritative_refresh)
    window._manual_import_done = False
    window._manual_import_refreshed = False

    dialog = StartupDialog(
        parent=window,
        cloud_enabled=False,
        on_import=window._import_source_artifact_manual,
    )
    button_box = dialog.findChild(QDialogButtonBox)
    dialog_buttons = set(button_box.buttons()) if button_box is not None else set()
    import_buttons = [
        button for button in dialog.findChildren(QPushButton) if button not in dialog_buttons
    ]
    assert len(import_buttons) == 3
    import_buttons[0].click()
    qapp.processEvents()

    assert adapter.calls == [(SOURCE_SPEED_LARK, str(path), "incremental", "")]
    assert [name for name, _thread in lifecycle.calls] == ["preview", "confirm"]
    assert all(thread_id != ui_thread for _name, thread_id in lifecycle.calls)
    assert prompts and prompts[0][0] == ui_thread
    assert ("object_name", "costflow_source_import_progress") in progress_events
    assert ("progress", (4, 4)) in progress_events
    assert "4" in prompts[0][1]
    assert "1" in prompts[0][1]
    assert refreshes == [("load:True", ui_thread), ("repaint", ui_thread)]
    assert window._manual_import_done is True
    assert window._manual_import_refreshed is True
    assert dialog.checks[SOURCE_SPEED_LARK].isChecked() is False

    lifecycle = _Lifecycle()
    ramp_adapter = _Adapter(lifecycle)
    _install_adapter(window, monkeypatch, ramp_adapter)
    from PyQt6.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_a, **_k: pytest.fail("Ramp must not ask for a form"))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Cancel),
    )
    monkeypatch.setattr(
        window,
        "load_default_excel",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("cancel must not refresh")),
    )
    window._manual_import_done = False
    window._manual_import_refreshed = False

    assert window._import_source_artifact_manual(SOURCE_RAMP) is False

    assert ramp_adapter.calls == [(SOURCE_RAMP, str(path), "snapshot", "")]
    assert [name for name, _thread in lifecycle.calls] == ["preview", "cancel"]
    assert all(thread_id != ui_thread for _name, thread_id in lifecycle.calls)
    assert window._manual_import_done is False
    assert window._manual_import_refreshed is False
    qapp.processEvents()

    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, text, *_args, **_kwargs: warnings.append(text)),
    )
    monkeypatch.setattr(
        window,
        "load_default_excel",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("failed lifecycle must not refresh")
        ),
    )
    monkeypatch.setattr(
        window,
        "_on_manual_source_import_worker_finished_signal",
        lambda: None,
    )
    cases = [
        ("preview", "permission_denied", "diag-permission"),
        ("confirm", "import_conflict", "diag-stale"),
        ("preview", "network_error", "diag-network"),
    ]
    for stage, code, diagnostics_id in cases:
        error = RawImportFailed(
            "safe lifecycle failure",
            status=409 if stage == "confirm" else 403,
            code=code,
            operation_id=f"op-{code}",
            diagnostics_id=diagnostics_id,
        )
        lifecycle = _Lifecycle(failure=error, failure_stage=stage)
        _install_adapter(window, monkeypatch, _Adapter(lifecycle))
        window._manual_import_done = False
        window._manual_import_refreshed = False
        warnings.clear()

        assert window._import_source_artifact_manual(SOURCE_PAYMENT_LARK) is False

        qtbot.waitUntil(lambda: bool(warnings), timeout=3000)
        assert warnings
        assert code in warnings[-1]
        assert diagnostics_id in warnings[-1]
        assert window._manual_import_done is False
        assert window._manual_import_refreshed is False


@pytest.mark.parametrize("legacy_status", ["succeeded", "awaiting_confirmation"])
def test_legacy_flow_source_lifecycle_invalidates_caches_only_after_confirm(tmp_path, monkeypatch, legacy_status) -> None:
    from costflow.services.business_api_source_imports import (
        BusinessApiFlowSourceImportAdapter,
    )

    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"xlsx")
    events: list[str] = []
    requests = []

    class FakeRawClient:
        def resume(self, request, **kwargs):
            requests.append(request)
            events.append("resume")
            return {
                "run_id": "run-1",
                "preview_token": "token-1",
                "status": legacy_status,
                "revision": 4,
                "report": {"rows": 1},
            }

        def upload(self, *_args, **_kwargs):
            raise AssertionError("retired legacy recovery cannot upload again")

        def confirm(self, request, *, run_id, preview_token):
            raise AssertionError("retired legacy recovery cannot confirm again")

        def cancel(self, request, *, run_id):
            assert request is requests[-1]
            events.append("cancel")
            return {"run_id": run_id, "status": "cancelled"}

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **_kwargs: FakeRawClient(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_business_api_client_from_cloud",
        lambda _db, _cloud: type(
            "RevisionClient",
            (),
            {
                "is_available": lambda self: True,
                "source_revision": lambda self, **kwargs: 3,
            },
        )(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.invalidate_all_read_model_caches",
        lambda _db: events.append("invalidate_read_models"),
    )
    monkeypatch.setattr(
        "costflow.services.split_cache.invalidate_source_split_cache",
        lambda _db: events.append("invalidate_split"),
    )

    cloud = type("Cloud", (), {"session_id": lambda self: "session-1"})()
    adapter = BusinessApiFlowSourceImportAdapter(
        object(),
        cloud,
        org_id="org-cloud",
    )
    # An existing raw-file preview must resume through its original protocol.
    slot = adapter._identity_slot(import_type="source_speed_lark", file_path=str(path),
                                  import_mode="incremental", form_key="")
    adapter._save_pending_identity(slot, {"idempotency_key": "source_speed_lark-legacy",
                                         "base_revision": 3, "protocol": "raw_file"})
    lifecycle = adapter.begin_import(
        source_key="speed_lark",
        file_path=str(path),
    )

    assert events == []
    if legacy_status == "succeeded":
        # Only the durable, already committed result invalidates the cache.
        assert lifecycle.preview()["status"] == "succeeded"
        assert events == ["resume", "invalidate_read_models", "invalidate_split"]
    else:
        # The superseded protocol must retire an uncommitted preview without
        # writing business data or claiming the cached data is now stale.
        with pytest.raises(RawImportFailed) as failure:
            lifecycle.preview()
        assert failure.value.code == "legacy_lark_restart_required"
        assert events == ["resume", "cancel"]
    request = requests[0]
    assert request.import_type == "source_speed_lark"
    assert request.org_id == "org-cloud"
    assert request.actor_session_id == "session-1"
    assert request.idempotency_key.startswith("source_speed_lark-")
    assert request.base_revision == 3


def test_flow_source_lifecycle_does_not_invalidate_for_resolution_preview() -> None:
    from costflow.services.business_api_source_imports import (
        BusinessApiSourceImportLifecycle,
    )

    events: list[str] = []

    class Worker:
        def confirm(self, *, ramp_resolutions=None):
            events.append("resolve" if ramp_resolutions else "confirm")
            if ramp_resolutions:
                return {
                    "run_id": "run-1",
                    "preview_token": "token-2",
                    "status": "awaiting_confirmation",
                    "report": {"identity_reconciliation": {"confirm_allowed": True}},
                }
            return {"status": "succeeded", "revision": 8}

    lifecycle = BusinessApiSourceImportLifecycle(
        Worker(),
        invalidate_caches=lambda: events.append("invalidate"),
    )
    resolution = {
        "ambiguity_id": "a" * 64,
        "pairs": [{"existing_record_key": "old", "incoming_index": 0}],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }

    assert lifecycle.confirm(ramp_resolutions=[resolution])["status"] == ("awaiting_confirmation")
    assert events == ["resolve"]
    assert lifecycle.confirm() == {"status": "succeeded", "revision": 8}
    assert events == ["resolve", "confirm", "invalidate"]


def test_flow_source_lifecycle_cancel_never_invalidates(tmp_path, monkeypatch) -> None:
    from costflow.services.business_api_source_imports import (
        BusinessApiFlowSourceImportAdapter,
    )

    path = tmp_path / "ramp.zip"
    path.write_bytes(b"zip")
    events: list[str] = []

    class FakeRawClient:
        def upload(self, _request, **_kwargs):
            events.append("preview")
            return {
                "run_id": "run-2",
                "preview_token": "token-2",
                "status": "awaiting_confirmation",
            }

        def cancel(self, _request, *, run_id):
            events.append("cancel")
            return {"run_id": run_id, "status": "cancelled"}

    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_raw_file_import_client_from_cloud",
        lambda _db, _cloud, **_kwargs: FakeRawClient(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_source_imports.build_business_api_client_from_cloud",
        lambda _db, _cloud: type(
            "RevisionClient",
            (),
            {
                "is_available": lambda self: True,
                "source_revision": lambda self, **kwargs: 2,
            },
        )(),
    )
    monkeypatch.setattr(
        "costflow.services.business_api_read_models.invalidate_all_read_model_caches",
        lambda _db: events.append("invalidated"),
    )
    monkeypatch.setattr(
        "costflow.services.split_cache.invalidate_source_split_cache",
        lambda _db: events.append("invalidated"),
    )

    cloud = type("Cloud", (), {"session_id": lambda self: "session-2"})()
    lifecycle = BusinessApiFlowSourceImportAdapter(object(), cloud).begin_import(
        source_key="ramp",
        file_path=str(path),
        form_key="other_ramp",
    )

    lifecycle.preview()
    assert lifecycle.cancel_preview() == {"run_id": "run-2", "status": "cancelled"}
    assert events == ["preview", "cancel"]


def test_httpx_raw_transport_streams_the_original_iterable(monkeypatch) -> None:
    from costflow.services.raw_file_import_client import HttpxRawImportTransport

    chunks = iter((b"ab", b"cd"))
    seen = {}

    class Response:
        status_code = 202
        content = b'{"ok":true}'

    class Client:
        def __init__(self, **kwargs):
            seen["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def request(self, method, url, *, headers, content):
            seen.update(method=method, url=url, headers=headers, content=content)
            seen["body"] = list(content)
            return Response()

    fake_httpx = type("Httpx", (), {"Client": Client})
    monkeypatch.setitem(__import__("sys").modules, "httpx", fake_httpx)
    transport = HttpxRawImportTransport(verify="pinned-ca")

    assert transport("POST", "https://api/imports/files", {"X": "1"}, chunks, 7.5) == (
        202,
        b'{"ok":true}',
    )
    assert seen["content"] is chunks
    assert seen["body"] == [b"ab", b"cd"]
    assert seen["client_kwargs"] == {
        "verify": "pinned-ca", "timeout": 7.5, "trust_env": False,
    }


def test_collected_source_does_not_report_complete_when_original_forms_pending(loaded_window, qapp, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    from costflow.services import business_api_read_models

    path = tmp_path / "pending.xlsx"
    path.write_bytes(b"fixture transport")
    lifecycle = _Lifecycle()
    original_confirm = lifecycle.confirm
    monkeypatch.setattr(lifecycle, "confirm", lambda: {**original_confirm(),
        "original_form_refresh": {"status": "pending", "remaining": 250, "error_code": "network_error"}})
    _install_adapter(loaded_window, monkeypatch, _Adapter(lifecycle))
    _forbid_local_authority(monkeypatch)
    monkeypatch.setattr(SourceImportPreviewDialog, "question", lambda *_a, **_kw: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *_a: None)
    monkeypatch.setattr(business_api_read_models, "business_api_read_models_enabled", lambda _db: True)
    for name in ("finish_combined_refresh_if_ready", "_start_next_lark_source_refresh",
                 "_start_business_api_flow_projection_refresh", "schedule_refresh_reload"):
        monkeypatch.setattr(loaded_window, name, lambda: None)
    loaded_window.refresh_pending = {"speed_lark"}
    loaded_window.refresh_successes, loaded_window.refresh_failures, loaded_window.refresh_results = [], [], {}
    loaded_window.on_source_refresh_succeeded("speed_lark", str(path), str(path))
    assert not loaded_window.refresh_successes
    assert loaded_window.refresh_results["speed_lark"][0] == "original_form_pending"
    assert loaded_window.refresh_failures[0]["facts"]["source_committed"] is True
    assert loaded_window.refresh_failures[0]["facts"]["original_form_refresh"]["remaining"] == 250

from __future__ import annotations

import threading
from pathlib import Path

from costflow.services.raw_file_import_client import RawImportFailed


class _Lifecycle:
    def __init__(
        self,
        *,
        rows: int = 1,
        skipped: int = 0,
        failure: Exception | None = None,
        failure_stage: str = "",
        business_changed: bool | None = None,
    ) -> None:
        self.rows = rows
        self.skipped = skipped
        self.failure = failure
        self.failure_stage = failure_stage
        self.business_changed = business_changed
        self.calls: list[tuple[str, int]] = []

    def preview(self, *, progress=None):
        self.calls.append(("preview", threading.get_ident()))
        if progress is not None:
            progress(4, 4)
        if self.failure_stage == "preview" and self.failure is not None:
            raise self.failure
        return {
            "run_id": f"run-{id(self)}",
            "preview_token": f"token-{id(self)}",
            "status": "awaiting_confirmation",
            "report": {"rows": self.rows, "rows_skipped": self.skipped},
        }

    def confirm(self):
        self.calls.append(("confirm", threading.get_ident()))
        if self.failure_stage == "confirm" and self.failure is not None:
            raise self.failure
        response = {
            "ok": True,
            "rows_imported": self.rows,
            "rows_skipped": self.skipped,
        }
        if self.business_changed is not None:
            response.update(business_changed=self.business_changed,
                            receipt_status="applied" if self.business_changed else "audit_only",
                            rows_changed=self.rows if self.business_changed else 0,
                            queued_jobs=[{"job_id": "changed-job"}] if self.business_changed else [])
        return response

    def cancel_preview(self):
        self.calls.append(("cancel", threading.get_ident()))
        return {"run_id": f"run-{id(self)}", "status": "cancelled"}

    def cancel(self) -> None:
        self.calls.append(("cancel_upload", threading.get_ident()))


def test_contract_entry_exposes_json_through_existing_guarded_lifecycle():
    from types import SimpleNamespace

    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.services.permission_contract import ACTION_IMPORT_CONTRACT_LEDGER

    calls = []
    window = SimpleNamespace(
        _v2_run_guarded_cloud_file_import=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    AnalysisMixin._v2_import_contract_ledger(window)
    assert len(calls) == 1
    args, options = calls[0]
    assert args[0] == ACTION_IMPORT_CONTRACT_LEDGER
    assert options["import_type"] == "contract_ledger"
    assert options["file_filter"] == "Excel/CSV/JSON (*.xlsx *.xls *.xlsm *.csv *.json)"


def test_business_import_lifecycle_ignores_stale_worker_terminal_signal(loaded_window) -> None:
    window = loaded_window
    active_worker = object()
    window._v2_business_import_worker = active_worker
    window._v2_business_import_terminal = False
    window._v2_business_import_result = ("failed", RuntimeError("pending"))

    window._v2_on_business_import_worker_finished(object())

    assert window._v2_business_import_terminal is False
    assert window._v2_business_import_result[1].args == ("pending",)


def test_unchanged_and_mixed_master_imports_finish_with_truthful_batch_state(
    loaded_window, qapp, tmp_path, monkeypatch
):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    from costflow.services import business_api_source_imports as imports
    from costflow.services import i18n

    window = loaded_window
    paths = [str(tmp_path / f"projects-{index}.xlsx") for index in range(2)]
    for path in paths:
        Path(path).write_bytes(b"synthetic workbook")
    lifecycles = {}
    messages, refreshes = [], []

    class Adapter:
        def __init__(self, *_args, **_kwargs):
            pass

        def begin_import(self, *, file_path, **_kwargs):
            return lifecycles[file_path]

    monkeypatch.setattr(imports, "BusinessApiFileImportAdapter", Adapter)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_args, **_kwargs: (paths, ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda _window, _title, text: messages.append(text))
    monkeypatch.setattr(window, "_v2_guard_import", lambda *_args: True)
    monkeypatch.setattr(window, "_v2_refresh_after_business_import", refreshes.append)
    for changed in ((False, False), (False, True), (True, False)):
        lifecycles.update({path: _Lifecycle(rows=2, business_changed=flag) for path, flag in zip(paths, changed, strict=True)})
        refreshes.clear()
        window._v2_upload_import_file_to_cloud(import_type="project_master", title="Import projects", allow_multiple=True)
        qapp.processEvents()
        assert refreshes == (["project_master"] if any(changed) else [])
        assert window._v2_business_import_batch_active is False
        assert window._v2_business_import_terminal is True
        assert window._v2_business_import_worker is None
        assert window._v2_business_import_loop is None
        assert window._v2_business_import_progress_dialog is None
        assert all([name for name, _thread in life.calls] == ["preview", "confirm"] for life in lifecycles.values())
        assert i18n.t("import.batch.unchanged").format(count=changed.count(False)) in messages[-1]


def test_close_cancelled_business_import_signals_stop_without_dialogs(
    loaded_window,
    monkeypatch,
) -> None:
    from PyQt6.QtWidgets import QMessageBox

    class Worker:
        close_cancel_requested = True
        failure = None

    worker = Worker()
    window = loaded_window
    window._v2_business_import_worker = worker
    window._v2_business_import_terminal = False
    window._v2_business_import_result = ("failed", RuntimeError("pending"))

    def forbid_dialog(*_args, **_kwargs):
        raise AssertionError("close-cancelled import must not publish a UI dialog")

    monkeypatch.setattr(QMessageBox, "question", staticmethod(forbid_dialog))
    window._v2_on_business_import_preview(worker, {"report": {}})
    window._v2_on_business_import_confirmed(worker, {})
    window._v2_on_business_import_cancelled(worker, {})
    window._v2_on_business_import_failed(worker, RuntimeError("cancelled"))
    window._v2_on_business_import_worker_finished(worker)

    assert window._v2_business_import_terminal is True
    assert window._v2_business_import_result == ("close_cancelled", None)


def test_close_cancelled_business_import_batch_stops_before_next_file(
    loaded_window,
    monkeypatch,
    tmp_path,
) -> None:
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    from costflow.services import business_api_source_imports as imports

    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    first.write_text("a\n", encoding="utf-8")
    second.write_text("b\n", encoding="utf-8")
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        staticmethod(lambda *_args, **_kwargs: ([str(first), str(second)], "")),
    )
    monkeypatch.setattr(
        imports,
        "BusinessApiFileImportAdapter",
        lambda *_args, **_kwargs: object(),
    )
    calls = []
    monkeypatch.setattr(
        loaded_window,
        "_v2_run_business_import_file_lifecycle",
        lambda **kwargs: calls.append(kwargs) or ("close_cancelled", None),
    )

    def forbid_dialog(*_args, **_kwargs):
        raise AssertionError("close-cancelled batch must not publish a UI dialog")

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(forbid_dialog))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(forbid_dialog))
    monkeypatch.setattr(
        loaded_window,
        "_v2_refresh_after_business_import",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("close-cancelled batch must not refresh")
        ),
    )

    loaded_window._v2_upload_import_file_to_cloud(
        import_type="off_process_cost",
        title="Import workers",
        allow_multiple=True,
    )

    assert [item["file_path"] for item in calls] == [str(first)]
    assert loaded_window._v2_business_import_batch_active is False


def test_project_info_toolbar_import_preserves_project_and_area_choice(
    loaded_window, qapp, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QMessageBox, QPushButton

    from costflow.services import i18n
    from costflow.views.grid_columns import ViewMode

    window = loaded_window
    window._v2_on_view_mode_changed(ViewMode.PROJECT_INFO)
    button = window._v2_top_toolbar.btn_master_import
    assert not button.isHidden()
    assert button.isEnabled()
    routed: list[str] = []
    monkeypatch.setattr(window, "_v2_guard_import", lambda *_args: True)
    monkeypatch.setattr(
        window,
        "_v2_upload_import_file_to_cloud",
        lambda **kwargs: routed.append(str(kwargs["import_type"])),
    )

    original_language = i18n.current_language()
    expectations = {
        "zh": {
            "project_info_import_project": "导入项目",
            "project_info_import_area": "导入面积",
            "project_info_import_api_review": "API名称待核对",
        },
        "en": {
            "project_info_import_project": "Import Project",
            "project_info_import_area": "Import Area",
            "project_info_import_api_review": "Review API project names",
        },
    }
    try:
        for language, expected_labels in expectations.items():
            i18n.set_language(language)
            for selected_id, expected_type in (
                ("project_info_import_project", "project_master"),
                ("project_info_import_area", "project_area"),
            ):
                observed: dict[str, object] = {}

                def choose(
                    box: QMessageBox,
                    *,
                    observed=observed,
                    selected_id=selected_id,
                ) -> int:
                    observed["dialog_object_name"] = box.objectName()
                    observed["labels"] = {item.objectName(): item.text() for item in box.buttons()}
                    target = box.findChild(QPushButton, selected_id)
                    assert target is not None
                    target.click()
                    return int(QMessageBox.DialogCode.Accepted)

                monkeypatch.setattr(QMessageBox, "exec", choose)
                button.click()
                qapp.processEvents()

                assert observed["dialog_object_name"] == "project_info_import_choice_dialog"
                assert observed["labels"] == expected_labels | {"": i18n.t("common.cancel")}
                assert routed.pop() == expected_type
    finally:
        i18n.set_language(original_language)


def test_project_review_uses_original_file_adapter_context_and_lifecycle(
    main_window, monkeypatch,
) -> None:
    from costflow.services import business_api_source_imports as imports

    window = main_window
    window._v2_cloud_org_id = "local"
    calls = []

    class Client:
        def is_available(self):
            return True

        def _actor_session(self):
            return "synthetic-session"

        def preview_project_directory_review(self, origin, **kwargs):
            calls.append(("preview", origin, kwargs))
            return {"status": "awaiting_confirmation", "run_id": "review-run",
                    "preview_token": "synthetic-preview", "base_revision": 7}

        def confirm_project_directory_review(self, run_id, **kwargs):
            calls.append(("confirm", run_id, kwargs))
            return {"status": "succeeded"}

    client = Client()

    def build_client(db, cloud):
        assert db is window._costflow_db
        assert cloud is window._costflow_cloud
        return client

    monkeypatch.setattr(imports, "build_business_api_client_from_cloud", build_client)
    adapter = window._v2_business_file_import_adapter()
    entries = [{"source_id": "source-1", "adoption": {"entity_id": "existing-uid"}}]
    lifecycle = adapter.begin_project_directory_review(
        client=adapter.project_directory_review_client(), origin_run_id="original-run", entries=entries,
    )
    assert lifecycle.preview()["base_revision"] == 7
    assert lifecycle.confirm() == {"status": "succeeded"}
    assert calls[0][0:2] == ("preview", "original-run")
    assert calls[0][2]["entries"] == entries
    assert calls[0][2]["request_id"]
    assert calls[1] == ("confirm", "review-run", {
        "preview_token": "synthetic-preview", "base_revision": 7,
    })


def test_business_import_ui_entries_share_explicit_background_lifecycle(
    loaded_window, qapp, tmp_path, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QFileDialog, QMessageBox, QProgressDialog, QPushButton

    from costflow.services import business_api_source_imports as imports
    from costflow.services import i18n

    window = loaded_window
    ui_thread = threading.get_ident()
    progress_objects: list[str] = []
    original_set_object_name = QProgressDialog.setObjectName

    def record_progress_object(dialog, value):
        progress_objects.append(str(value))
        return original_set_object_name(dialog, value)

    monkeypatch.setattr(QProgressDialog, "setObjectName", record_progress_object)
    paths = {
        name: str(tmp_path / name)
        for name in (
            "contract.xlsx",
            "areas.xlsx",
            "codes.xlsx",
        )
    }
    for path in paths.values():
        Path(path).write_bytes(b"xlsx")

    lifecycles = {
        paths["contract.xlsx"]: _Lifecycle(rows=2, skipped=1),
        paths["areas.xlsx"]: _Lifecycle(rows=3),
        paths["codes.xlsx"]: _Lifecycle(
            failure=RawImportFailed(
                "network unavailable",
                code="network_error",
                operation_id="op-business",
                diagnostics_id="diag-business",
            ),
            failure_stage="preview",
        ),
    }
    begin_calls: list[tuple[str, str]] = []

    class _Adapter:
        def __init__(self, db, cloud, *, org_id=""):
            assert db is window._costflow_db
            assert cloud is window._costflow_cloud
            assert org_id == ""

        def import_file(self, **_kwargs):
            raise AssertionError("legacy immediate BusinessApiFileImportAdapter.import_file called")

        def begin_import(self, *, import_type, file_path, source_detail=""):
            begin_calls.append((import_type, file_path))
            assert source_detail
            return lifecycles[file_path]

    monkeypatch.setattr(imports, "BusinessApiFileImportAdapter", _Adapter)

    dialog_calls: list[tuple[str, str]] = []
    selected_single = {"path": paths["contract.xlsx"]}

    def get_one(_parent, title, *_args, **_kwargs):
        dialog_calls.append(("one", title))
        return selected_single["path"], ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(get_one))

    decisions: list[QMessageBox.StandardButton] = []
    prompts: list[tuple[int, str]] = []

    def decide(_parent, _title, text, *_args, **_kwargs):
        prompts.append((threading.get_ident(), text))
        return decisions.pop(0)

    warnings: list[str] = []
    information: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(decide))
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _parent, _title, text, *_args, **_kwargs: warnings.append(text)),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, _title, text, *_args, **_kwargs: information.append(text)),
    )

    guard_allowed = {"value": False}
    guard_calls: list[tuple[str, str]] = []

    def guard(action, title):
        guard_calls.append((action, title))
        return guard_allowed["value"]

    monkeypatch.setattr(window, "_v2_guard_import", guard)
    refreshes: list[tuple[str, int]] = []
    monkeypatch.setattr(
        window,
        "_v2_recalc_and_refresh",
        lambda: refreshes.append(("recalc", threading.get_ident())),
    )
    monkeypatch.setattr(
        window,
        "_v2_after_master_data_changed",
        lambda: refreshes.append(("master", threading.get_ident())),
    )
    monkeypatch.setattr(
        window,
        "_v2_reload_cost_code_index",
        lambda: refreshes.append(("cost_codes", threading.get_ident())),
    )
    monkeypatch.setattr(
        window,
        "_v2_refresh_all_views",
        lambda: refreshes.append(("all", threading.get_ident())),
    )

    # Permission denial is decisive and happens before QFileDialog or adapter use.
    window._v2_import_contract_ledger()
    assert guard_calls and "contract ledger" in guard_calls[-1][1]
    assert dialog_calls == []
    assert begin_calls == []

    # Representative single-file confirm: network + confirm are off the UI thread,
    # then the existing domain refresh runs once on the UI thread.
    guard_allowed["value"] = True
    decisions[:] = [QMessageBox.StandardButton.Yes]
    window._v2_import_contract_ledger()
    qapp.processEvents()
    contract = lifecycles[paths["contract.xlsx"]]
    assert [name for name, _thread in contract.calls] == ["preview", "confirm"]
    assert all(thread_id != ui_thread for _name, thread_id in contract.calls)
    assert refreshes == [("recalc", ui_thread)]
    assert "costflow_business_import_progress" in progress_objects
    assert information[-1] == i18n.t("import.batch.summary").format(
        selected=1,
        confirmed=1,
        cancelled=0,
        failed=0,
        rows=2,
        skipped=1,
    )

    # Representative cancel: server cancel runs off-thread and master refresh never runs.
    refreshes.clear()
    selected_single["path"] = paths["areas.xlsx"]
    decisions[:] = [QMessageBox.StandardButton.Cancel]
    window._v2_import_project_areas()
    area = lifecycles[paths["areas.xlsx"]]
    assert [name for name, _thread in area.calls] == ["preview", "cancel"]
    assert all(thread_id != ui_thread for _name, thread_id in area.calls)
    assert refreshes == []
    assert information[-1] == i18n.t("import.batch.summary").format(
        selected=1,
        confirmed=0,
        cancelled=1,
        failed=0,
        rows=0,
        skipped=0,
    )

    # Representative failure: diagnostics are visible and no cost-code refresh occurs.
    refreshes.clear()
    selected_single["path"] = paths["codes.xlsx"]
    window._v2_import_scope_file()
    assert refreshes == []
    assert warnings and "network_error" in warnings[-1]
    assert "diag-business" in warnings[-1]
    assert information[-1] == i18n.t("import.batch.summary").format(
        selected=1,
        confirmed=0,
        cancelled=0,
        failed=1,
        rows=0,
        skipped=0,
    )

    # The seven generic UI entries route through the one shared lifecycle method.
    routed = []
    monkeypatch.setattr(
        window,
        "_v2_upload_import_file_to_cloud",
        lambda **kwargs: routed.append(kwargs),
    )
    window._v2_import_contract_ledger()
    window._v2_import_project_areas()
    window._v2_import_off_process_cost()
    window._v2_import_scope_file()
    master_kind = {"value": "project"}
    monkeypatch.setattr(window, "_v2_master_view_kind", lambda: master_kind["value"])

    def choose_project(box: QMessageBox) -> int:
        assert box.objectName() == "project_info_import_choice_dialog"
        target = box.findChild(QPushButton, "project_info_import_project")
        assert target is not None
        target.click()
        return int(QMessageBox.DialogCode.Accepted)

    monkeypatch.setattr(QMessageBox, "exec", choose_project)
    window._v2_master_import_excel()
    master_kind["value"] = "vendor"
    window._v2_master_import_excel()

    assert {item["import_type"] for item in routed} == {
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_master",
        "vendor_master",
    }


def test_contract_recovery_preview_warns_and_requires_explicit_decision(monkeypatch):
    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.services import i18n

    monkeypatch.setattr(i18n, "current_language", lambda: "en")
    preview = {"status": "recovery_confirmation_required", "run_id": "synthetic-run",
               "report": {"rows": 1}}
    assert "previous confirmation was interrupted" in format_source_import_preview("Contract", preview)


def test_recovery_deferred_handlers_keep_operation_and_show_localized_message(monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QMessageBox

    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.app.controllers.refresh import RefreshMixin
    from costflow.services import i18n

    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda owner, title, message: shown.append((title, message)))
    worker = SimpleNamespace(close_cancel_requested=False)
    response = {"status": "recovery_deferred", "persisted_status": "applying", "run_id": "synthetic-run"}
    owner = SimpleNamespace(
        _v2_business_import_worker=worker, _manual_source_import_worker=worker,
        _v2_close_business_import_progress=lambda: None,
        _v2_quit_business_import_loop=lambda: None,
        _close_manual_source_import_progress=lambda: None,
        _quit_manual_source_import_loop=lambda: None,
    )
    for language, retained in [("en", "original operation is retained"), ("zh", "原操作仍保留")]:
        monkeypatch.setattr(i18n, "current_language", lambda language=language: language)
        AnalysisMixin._v2_on_business_import_cancelled(owner, worker, response)
        assert owner._v2_business_import_result == ("recovery_deferred", response)
        RefreshMixin._on_manual_source_import_cancelled(owner, worker, response)
        for title, message in shown[-2:]:
            assert retained in message
            assert "cancel" not in title.lower()
            assert "取消" not in title

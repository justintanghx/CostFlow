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
    ) -> None:
        self.rows = rows
        self.skipped = skipped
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
            "run_id": f"run-{id(self)}",
            "preview_token": f"token-{id(self)}",
            "status": "awaiting_confirmation",
            "report": {"rows": self.rows, "rows_skipped": self.skipped},
        }

    def confirm(self):
        self.calls.append(("confirm", threading.get_ident()))
        if self.failure_stage == "confirm" and self.failure is not None:
            raise self.failure
        return {
            "ok": True,
            "rows_imported": self.rows,
            "rows_skipped": self.skipped,
        }

    def cancel_preview(self):
        self.calls.append(("cancel", threading.get_ident()))
        return {"run_id": f"run-{id(self)}", "status": "cancelled"}

    def cancel(self) -> None:
        self.calls.append(("cancel_upload", threading.get_ident()))


def test_business_import_lifecycle_ignores_stale_worker_terminal_signal(loaded_window) -> None:
    window = loaded_window
    active_worker = object()
    window._v2_business_import_worker = active_worker
    window._v2_business_import_terminal = False
    window._v2_business_import_result = ("failed", RuntimeError("pending"))

    window._v2_on_business_import_worker_finished(object())

    assert window._v2_business_import_terminal is False
    assert window._v2_business_import_result[1].args == ("pending",)


def test_business_import_ui_entries_share_explicit_background_lifecycle(
    loaded_window, qapp, tmp_path, monkeypatch
) -> None:
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    from costflow.services import business_api_source_imports as imports

    window = loaded_window
    ui_thread = threading.get_ident()
    paths = {
        name: str(tmp_path / name)
        for name in (
            "contract.xlsx",
            "areas.xlsx",
            "codes.xlsx",
            "budget-1.xlsx",
            "budget-2.xlsx",
            "budget-3.xlsx",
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
        paths["budget-1.xlsx"]: _Lifecycle(rows=4),
        paths["budget-2.xlsx"]: _Lifecycle(rows=5),
        paths["budget-3.xlsx"]: _Lifecycle(rows=6, skipped=2),
    }
    begin_calls: list[tuple[str, str]] = []

    class _Adapter:
        def __init__(self, db, cloud):
            assert db is window._costflow_db
            assert cloud is window._costflow_cloud

        def import_file(self, **_kwargs):
            raise AssertionError("legacy immediate BusinessApiFileImportAdapter.import_file called")

        def begin_import(self, *, import_type, file_path, source_detail=""):
            begin_calls.append((import_type, file_path))
            assert source_detail
            return lifecycles[file_path]

    monkeypatch.setattr(imports, "BusinessApiFileImportAdapter", _Adapter)

    dialog_calls: list[tuple[str, str]] = []
    selected_single = {"path": paths["contract.xlsx"]}
    selected_multi = {
        "paths": [
            paths["budget-1.xlsx"],
            paths["budget-2.xlsx"],
            paths["budget-3.xlsx"],
        ]
    }

    def get_one(_parent, title, *_args, **_kwargs):
        dialog_calls.append(("one", title))
        return selected_single["path"], ""

    def get_many(_parent, title, *_args, **_kwargs):
        dialog_calls.append(("many", title))
        return list(selected_multi["paths"]), ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(get_one))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(get_many))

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
    assert "confirmed=1" in information[-1]

    # Representative cancel: server cancel runs off-thread and master refresh never runs.
    refreshes.clear()
    selected_single["path"] = paths["areas.xlsx"]
    decisions[:] = [QMessageBox.StandardButton.Cancel]
    window._v2_import_project_areas()
    area = lifecycles[paths["areas.xlsx"]]
    assert [name for name, _thread in area.calls] == ["preview", "cancel"]
    assert all(thread_id != ui_thread for _name, thread_id in area.calls)
    assert refreshes == []
    assert "cancelled=1" in information[-1]

    # Representative failure: diagnostics are visible and no cost-code refresh occurs.
    refreshes.clear()
    selected_single["path"] = paths["codes.xlsx"]
    window._v2_import_scope_file()
    assert refreshes == []
    assert warnings and "network_error" in warnings[-1]
    assert "diag-business" in warnings[-1]
    assert "failed=1" in information[-1]

    # Multi-file budget import prompts and completes every selected file serially.
    refreshes.clear()
    decisions[:] = [
        QMessageBox.StandardButton.Yes,
        QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Yes,
    ]
    before = len(begin_calls)
    window._v2_import_project_budget()
    budget_calls = begin_calls[before:]
    assert budget_calls == [
        ("project_budget", paths["budget-1.xlsx"]),
        ("project_budget", paths["budget-2.xlsx"]),
        ("project_budget", paths["budget-3.xlsx"]),
    ]
    assert [name for name, _thread in lifecycles[paths["budget-1.xlsx"]].calls] == [
        "preview",
        "confirm",
    ]
    assert [name for name, _thread in lifecycles[paths["budget-2.xlsx"]].calls] == [
        "preview",
        "cancel",
    ]
    assert [name for name, _thread in lifecycles[paths["budget-3.xlsx"]].calls] == [
        "preview",
        "confirm",
    ]
    for file_path in selected_multi["paths"]:
        assert all(thread_id != ui_thread for _name, thread_id in lifecycles[file_path].calls)
    assert refreshes == [("recalc", ui_thread)]
    assert "selected=3" in information[-1]
    assert "confirmed=2" in information[-1]
    assert "cancelled=1" in information[-1]
    assert "failed=0" in information[-1]
    assert all(thread_id == ui_thread for thread_id, _text in prompts)

    # All eight existing UI entries still route through the one shared lifecycle method.
    routed = []
    monkeypatch.setattr(
        window,
        "_v2_upload_import_file_to_cloud",
        lambda **kwargs: routed.append(kwargs),
    )
    window._v2_import_contract_ledger()
    window._v2_import_project_areas()
    window._v2_import_worker_roster()
    window._v2_import_off_process_cost()
    window._v2_import_scope_file()
    window._v2_import_project_budget()
    master_kind = {"value": "project"}
    monkeypatch.setattr(window, "_v2_master_view_kind", lambda: master_kind["value"])
    window._v2_master_import_excel()
    master_kind["value"] = "vendor"
    window._v2_master_import_excel()

    assert {item["import_type"] for item in routed} == {
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
        "worker_roster",
    }
    budget_route = next(item for item in routed if item["import_type"] == "project_budget")
    assert budget_route["allow_multiple"] is True

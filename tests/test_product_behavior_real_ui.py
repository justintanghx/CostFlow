from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QEvent, QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QMainWindow,
    QMessageBox,
    QPushButton,
)

from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode
from scripts import phase9_product_behavior_parity as inventory_gate
from scripts import phase9_product_behavior_real_ui as harness

ROOT = Path(__file__).parents[1]


def _git_binding(root: Path = ROOT) -> dict[str, str]:
    return {
        "commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip(),
        "tree": subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=root, text=True
        ).strip(),
    }


def _write_json(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _contract(path: Path) -> Path:
    return _write_json(
        path,
        {
            "schema": "costflow.product_behavior_parity.contract.v1",
            "required_views": ["flow"],
            "required_imports": [],
            "runtime_scenarios": [],
        },
    )


def _fixture(path: Path) -> Path:
    return _write_json(
        path,
        {
            "schema": "costflow.product_behavior_fixture.v1",
            "fixture_id": "fixture-real-ui-001",
            "seed": 222,
            "data": {"records": [{"record_id": "row-1", "amount": "10.00"}]},
        },
    )


def _inventory(path: Path) -> Path:
    return _write_json(
        path,
        {
            "schema": "costflow.product_behavior_entry_inventory.v1",
            "binding": _git_binding(),
            "ready": True,
            "scan_errors": [],
            "operations": [],
        },
    )


@pytest.fixture
def real_main_window(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("HOME", str(tmp_path / "Home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "Home"))
    app = QApplication.instance() or QApplication(["product-behavior-identity-test"])
    assert app is not None
    from costflow.app.main_window import MainWindow

    window = MainWindow()
    try:
        yield window
    finally:
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            window.close()
        app.processEvents()
        db = getattr(window, "_costflow_db", None)
        if db is not None:
            db.close()
            window._costflow_db = None
        window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_real_window_identity_rejects_generic_qmainwindow() -> None:
    app = QApplication.instance() or QApplication(["product-behavior-fake-window-test"])
    assert app is not None
    fake = QMainWindow()

    with pytest.raises(harness.HarnessError, match="exact CostFlow MainWindow"):
        harness._real_window_identity(fake, runtime_root=ROOT)


def test_real_window_identity_binds_actual_costflow_class_and_source(real_main_window) -> None:
    identity = harness._real_window_identity(real_main_window, runtime_root=ROOT)

    assert identity["class"] == "costflow.app.main_window.MainWindow"
    assert Path(identity["source"]) == (ROOT / "costflow/app/main_window.py").resolve()
    assert len(identity["source_sha256"]) == 64


def test_old_reference_startup_runs_real_launcher_data_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class Window:
        _costflow_load_worker = None
        all_records = []

        def ensure_db_only(self) -> None:
            calls.append("ensure_db_only")

        def ensure_costflow(self) -> None:
            calls.append("ensure_costflow")

        def ask_initial_lark_refresh(self) -> None:
            calls.append("ask_initial_lark_refresh")
            self.all_records = [{"record_key": "reference-row"}]

    app = SimpleNamespace(processEvents=lambda: calls.append("processEvents"))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

    harness._initialize_old_window(Window(), app)

    assert calls[:3] == [
        "ensure_db_only",
        "ensure_costflow",
        "ask_initial_lark_refresh",
    ]
    assert calls[-1] == "processEvents"
    assert os.environ["PYTEST_CURRENT_TEST"] == "product-behavior-terminal"


def test_old_reference_startup_fails_closed_on_empty_profile() -> None:
    class FinishedWorker:
        @staticmethod
        def isRunning() -> bool:
            return False

    window = SimpleNamespace(
        ensure_db_only=lambda: None,
        ensure_costflow=lambda: None,
        ask_initial_lark_refresh=lambda: None,
        _costflow_load_worker=FinishedWorker(),
        all_records=[],
    )
    app = SimpleNamespace(processEvents=lambda: None)

    with pytest.raises(harness.HarnessError, match="produced no loaded source records"):
        harness._initialize_old_window(window, app)


def test_tracked_probe_clicks_real_costflow_view_control(real_main_window, tmp_path: Path) -> None:
    binding = _git_binding()
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={
            "real_ui_bindings": {
                "view:flow:enter": {
                    "object_path": "_v2_home_view_buttons.flow",
                    "control_id": "home.view.flow",
                    "interaction": {"kind": "click"},
                }
            }
        },
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=binding,
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    control_id, snapshot = harness._perform(
        probe.operation_binding({"operation_id": "view:flow:enter"}),
        real_main_window,
    )

    assert control_id == "home.view.flow"
    assert snapshot["class_name"] == "QToolButton"
    assert real_main_window._v2_view_mode.value == "flow"

    from PyQt6.QtGui import QStandardItem, QStandardItemModel
    from PyQt6.QtWidgets import QTableView

    table = QTableView(real_main_window)
    model = QStandardItemModel(table)
    model.appendRow(QStandardItem("editable"))
    table.setModel(model)
    observed = []
    table.doubleClicked.connect(observed.append)
    harness._perform(
        {
            "target": table,
            "control_id": "grid.edit",
            "interaction": {"kind": "model_double_click", "row": 0, "column": 0},
        },
        real_main_window,
    )

    assert observed and observed[0].isValid()
    model.clear()
    _control, empty_state = harness._perform(
        {
            "target": table,
            "control_id": "grid.edit.empty",
            "interaction": {"kind": "empty_model_edit"},
        },
        real_main_window,
    )

    assert empty_state["interaction_receipt"]["empty_model_observed"] is True


def test_static_unique_control_uses_exact_inventory_identity_when_qt_id_is_absent(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton

    button = real_main_window.btn_find
    original_find_children = real_main_window.findChildren
    action_scan_attempted = False

    def find_children(kind, *args, **kwargs):
        nonlocal action_scan_attempted
        if kind is QAbstractButton:
            return [button]
        if kind is QAction:
            action_scan_attempted = True
            raise AssertionError("button identity must not scan transient QActions")
        return original_find_children(kind, *args, **kwargs)

    monkeypatch.setattr(real_main_window, "findChildren", find_children)
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    operation = {
        "source": "static_inventory",
        "inventory_id": "static:button:costflow/app/main_window.py:search",
        "operation_id": "inventory:static:button:costflow/app/main_window.py:search",
        "static_attributes": {"label_or_key": button.text()},
    }

    binding = probe.operation_binding(operation)

    assert binding["target"] is button
    assert binding["semantic_control_id"] == "static:button:costflow/app/main_window.py:search"
    assert action_scan_attempted is False


def test_view_operation_binding_uses_exact_real_controller_entry(
    real_main_window, tmp_path: Path
) -> None:
    from costflow.services import i18n

    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    expected = {"expand": "grid.splits.show"}
    for operation, control_id in expected.items():
        binding = probe.operation_binding({"operation_id": f"view:project_info:{operation}"})
        assert binding["control_id"] == control_id
        assert harness._belongs_to_window(binding["target"], real_main_window)

    original_language = i18n.current_language()
    try:
        i18n.set_language("en")
        real_main_window._v2_top_toolbar.retranslate()
        binding = probe.operation_binding({"operation_id": "view:project_info:expand"})
        assert binding["target"].text() == "Show Split Rows"
    finally:
        i18n.set_language(original_language)
        real_main_window._v2_top_toolbar.retranslate()


def test_static_duplicate_label_binds_to_declared_view_owner(
    real_main_window, tmp_path: Path
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    payment = real_main_window._v2_payment_widget._btn_jump
    budget = real_main_window._v2_budget_workbook.btn_jump
    assert payment.text() == budget.text()
    assert payment.objectName() == "payment_jump_project"
    assert payment.property("costflow_action_id") == "payment.jump_project"
    assert budget.objectName() == "budget_jump_project"
    assert budget.property("costflow_action_id") == "budget.jump_project"
    contract = json.loads(
        (ROOT / "scripts" / "product_behavior_parity_contract_v1.json").read_text(encoding="utf-8")
    )
    inventories = [inventory_gate.build_entry_inventory(repo=ROOT, ref="HEAD", contract=contract)]
    generated = [
        row
        for inventory in inventories
        for row in inventory["operations"]
        if row.get("source") == "static_inventory"
        and row.get("static_attributes", {}).get("path")
        in {"costflow/views/payment_widget.py", "costflow/views/budget_workbook.py"}
        and row.get("static_attributes", {}).get("translation_key")
        in {"wd.payment.jump", "wd.budget.jump"}
    ]
    assert {
        row["static_attributes"].get("action_id")
        for row in generated
        if row["static_attributes"].get("action_id")
    } == {"payment.jump_project", "budget.jump_project"}
    for operation in generated:
        binding = probe.operation_binding(operation)
        expected = (
            payment if operation["static_attributes"]["action_id"].startswith("payment") else budget
        )
        assert binding["target"] is expected
        assert binding["semantic_control_id"] == operation["inventory_id"]
        assert binding["interaction"]["kind"] == "modal_cancel_click"


def test_modal_click_waits_for_real_dialog_lifecycle(real_main_window) -> None:
    button = QPushButton("Open", real_main_window)
    button.setObjectName("test_modal_open")

    def open_modal() -> None:
        dialog = QDialog(real_main_window)
        dialog.setObjectName("test_modal_dialog")
        dialog.exec()

    button.clicked.connect(open_modal)

    control_id, state = harness._perform(
        {
            "target": button,
            "control_id": "test.modal.open",
            "interaction": {"kind": "modal_cancel_click"},
        },
        real_main_window,
    )

    assert control_id == "test.modal.open"
    assert state["object_name"] == "test_modal_open"
    assert QApplication.activeModalWidget() is None


def test_modal_action_executes_without_leaving_a_modal(real_main_window) -> None:
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QMessageBox

    action = QAction("Open", real_main_window)
    action.setObjectName("test_modal_action")
    boxes: list[QMessageBox] = []

    def open_modal() -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, "Save", "No workbook", parent=real_main_window)
        box.setObjectName("test_modal_action_dialog")
        boxes.append(box)
        box.exec()

    action.triggered.connect(open_modal)

    control_id, state = harness._perform(
        {
            "target": action,
            "control_id": "test.modal.action",
            "interaction": {"kind": "modal_cancel_trigger"},
        },
        real_main_window,
    )

    assert control_id == "test.modal.action"
    assert state["object_name"] == "test_modal_action"
    assert QApplication.activeModalWidget() is None


@pytest.mark.timeout(15)
def test_static_qaction_uses_modal_safe_trigger(real_main_window, tmp_path: Path) -> None:
    from PyQt6.QtCore import (
        QEventLoop,
        QObject,
        Qt,
        QThread,
        pyqtSignal,
        pyqtSlot,
    )
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QMenu, QToolButton

    action = QAction("Terminal Static Action", real_main_window)
    action.setProperty("costflow_action_id", "terminal.columns.toggle")
    real_main_window.addAction(action)
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    binding = probe.operation_binding(
        {
            "source": "static_inventory",
            "inventory_id": "static:qaction:stable:terminal.columns.toggle:occurrence-1",
            "static_category": "qaction",
            "static_attributes": {
                "owner": "TopToolbar.__init__",
                "action_id": "terminal.columns.toggle",
                "label_or_key": "Terminal Static Action",
                "path": "costflow/app/main_window.py",
                "definition": "addAction('Terminal Static Action')",
            },
        }
    )

    assert binding["target"] is action
    assert binding["interaction"]["kind"] == "modal_cancel_trigger"

    menu_action_ids = {
        "ai.batch_cost_analysis",
        "ai.cost_analysis_summary",
        "ai.install_translation_model",
        "language.toggle",
        "manual_import.format_help",
        "manual_import.source_file",
        "panels.combined.toggle",
        "splits.hide",
        "splits.open_parents",
        "splits.show",
        "translate.cell",
        "update.check",
    }
    menu_bindings = [
        probe.operation_binding(
            {
                "source": "static_inventory",
                "inventory_id": f"static:qaction:stable:{action_id}:occurrence-1",
                "static_category": "qaction",
                "static_attributes": {
                    "owner": "build_menus",
                    "action_id": action_id,
                    "path": "costflow/views/shell/top_menu_bar.py",
                    "definition": f"setProperty('costflow_action_id', {action_id!r})",
                },
            }
        )
        for action_id in sorted(menu_action_ids)
    ]

    resolved_menu_ids = {
        binding["target"].property("costflow_action_id")
        or (
            "language.toggle"
            if binding["target"] is getattr(real_main_window.menuWidget(), "_lang_button", None)
            else ""
        )
        for binding in menu_bindings
    }
    assert resolved_menu_ids == menu_action_ids
    assert {binding["interaction"]["kind"] for binding in menu_bindings} == {
        "modal_cancel_trigger",
        "modal_cancel_click",
    }

    class AsyncModalWorker(QThread):
        completed = pyqtSignal()

        def run(self) -> None:
            time.sleep(0.05)
            self.completed.emit()

    class AsyncModalReceiver(QObject):
        called = False
        ran_on_gui_thread = False

        @pyqtSlot()
        def open_modal(self) -> None:
            self.called = True
            self.ran_on_gui_thread = QThread.currentThread() is QApplication.instance().thread()
            dialog = QMessageBox(
                QMessageBox.Icon.Warning,
                "Async worker",
                "Worker completed",
                QMessageBox.StandardButton.Ok,
                real_main_window,
            )
            dialog.setObjectName("test_async_static_action_dialog")
            QTimer.singleShot(1000, dialog.reject)
            dialog.setModal(True)
            dialog.show()
            modal_loop = QEventLoop()
            dialog.finished.connect(modal_loop.quit)
            if dialog.isVisible():
                modal_loop.exec()

    async_worker = AsyncModalWorker(real_main_window)
    async_receiver = AsyncModalReceiver(real_main_window)
    async_worker.completed.connect(async_receiver.open_modal, Qt.ConnectionType.QueuedConnection)
    action.triggered.connect(async_worker.start)

    async_started_at = time.monotonic()
    _control_id, async_state = harness._perform(binding, real_main_window)
    async_elapsed = time.monotonic() - async_started_at

    assert async_worker.isFinished()
    assert async_receiver.called
    assert async_receiver.ran_on_gui_thread
    assert async_elapsed < 0.8
    assert async_state["interaction_receipt"]["modal_observed"] is True
    assert (
        async_state["interaction_receipt"]["modal_object_name"] == "test_async_static_action_dialog"
    )
    assert QApplication.activeModalWidget() is None

    menu_widget = real_main_window.menuWidget()
    cycle_button = QToolButton(menu_widget)
    first_menu = QMenu(cycle_button)
    second_menu = QMenu(cycle_button)
    first_menu.addMenu(second_menu)
    second_menu.addMenu(first_menu)
    cycle_action = second_menu.addAction("Terminal Cyclic Menu Action")
    cycle_action.setProperty("costflow_action_id", "terminal.cyclic_menu")
    cycle_button.setMenu(first_menu)
    started_at = time.monotonic()
    cycle_binding = probe.operation_binding(
        {
            "source": "static_inventory",
            "inventory_id": "static:qaction:stable:terminal.cyclic_menu:occurrence-1",
            "static_category": "qaction",
            "static_attributes": {
                "owner": "build_menus",
                "action_id": "terminal.cyclic_menu",
                "path": "costflow/views/shell/top_menu_bar.py",
                "definition": ("setProperty('costflow_action_id', 'terminal.cyclic_menu')"),
            },
        }
    )
    elapsed = time.monotonic() - started_at

    assert cycle_binding["target"] is cycle_action
    assert elapsed < 0.5

    undo_redo_bindings = []
    for action_id in ("edit.undo", "edit.redo"):
        operation = {
            "source": "static_inventory",
            "inventory_id": f"static:button:stable:{action_id}:occurrence-1",
            "static_category": "button",
            "static_attributes": {
                "owner": "TopToolbar.__init__",
                "action_id": action_id,
                "path": "costflow/views/toolbar.py",
                "definition": f"setProperty('costflow_action_id', {action_id!r})",
            },
        }
        undo_redo_bindings.append(probe.operation_binding(operation))

    assert [binding["interaction"] for binding in undo_redo_bindings] == [
        {"kind": "undo_redo_state_change", "direction": "undo"},
        {"kind": "undo_redo_state_change", "direction": "redo"},
    ]
    receipts = [
        harness._perform(binding, real_main_window)[1]["interaction_receipt"]
        for binding in undo_redo_bindings
    ]
    assert [receipt["direction"] for receipt in receipts] == ["undo", "redo"]
    assert all(receipt["state_change_observed"] is True for receipt in receipts)

    dynamic = probe.operation_binding(
        {
            "source": "static_inventory",
            "inventory_id": (
                "static:button:costflow/views/source_data_dialog.py:"
                "sourcerowdatadialog.__init__:cancel:occurrence-1"
            ),
            "static_category": "button",
            "static_attributes": {
                "owner": "SourceRowDataDialog.__init__",
                "label_or_key": "Cancel",
                "path": "costflow/views/source_data_dialog.py",
                "definition": "QPushButton('Cancel')",
            },
        }
    )

    assert dynamic["target"].text() == "Cancel"
    assert dynamic["interaction"]["kind"] == "click"
    assert harness._perform(dynamic, real_main_window)[0].startswith("inventory.")

    context_action = probe.operation_binding(
        {
            "source": "static_inventory",
            "inventory_id": "static:context_menu:stable:clipboard.copy_cell:occurrence-1",
            "static_category": "context_menu",
            "static_attributes": {
                "owner": "populate_standard_grid_context_menu",
                "action_id": "clipboard.copy_cell",
                "path": "costflow/views/grid_context_menu.py",
                "definition": "menu.addAction('Copy')",
            },
        }
    )

    assert context_action["target"].property("costflow_action_id") == "clipboard.copy_cell"
    assert context_action["interaction"]["kind"] == "modal_cancel_trigger"
    assert harness._perform(context_action, real_main_window)[0].startswith("inventory.")

    contract_action = probe.operation_binding(
        {
            "source": "static_inventory",
            "inventory_id": ("static:context_menu:stable:contract.open_preview_link:occurrence-1"),
            "static_category": "context_menu",
            "static_attributes": {
                "owner": "GridInteractionMixin._v2_build_grid_context_extra_sections",
                "action_id": "contract.open_preview_link",
                "path": "costflow/app/controllers/grid_interaction.py",
                "definition": "GridContextMenuSection(contract.open_preview_link)",
            },
        }
    )

    assert contract_action["target"].property("costflow_action_id") == "contract.open_preview_link"
    assert contract_action["interaction"]["kind"] == "modal_cancel_trigger"


def test_grid_state_fails_closed_on_non_numeric_visible_amount(
    real_main_window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    model = SimpleNamespace(
        rows=lambda: [
            SimpleNamespace(row_id="row-1", cells={"amount": "10.00 / ¥"}),
            SimpleNamespace(row_id="row-2", cells={"amount": "(1.50)"}),
        ],
        columns=lambda: [SimpleNamespace(key="amount", is_amount=True)],
    )
    monkeypatch.setattr(
        real_main_window,
        "_v2_dyn_grid",
        SimpleNamespace(grid_model=lambda: model),
    )

    assert probe._grid_state()["totals"] == {"amount": "8.50"}
    model.rows = lambda: [SimpleNamespace(row_id="row-1", cells={"amount": "invalid"})]

    with pytest.raises(harness.HarnessError, match="visible amount cell is not numeric"):
        probe._grid_state()


def test_harness_has_no_arbitrary_adapter_cli() -> None:
    parser = harness.build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "--kind",
                "current",
                "--contract",
                "contract.json",
                "--entry-inventory",
                "inventory.json",
                "--runtime-root",
                str(ROOT),
                "--adapter",
                "fake.py",
            ]
        )


def test_formal_harness_cli_rejects_historical_client_execution() -> None:
    with pytest.raises(SystemExit):
        harness.build_parser().parse_args(
            [
                "--kind",
                "old",
            ]
        )


def test_current_harness_fails_closed_without_staging_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    with pytest.raises(harness.HarnessError, match="COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"):
        harness.run_harness(
            kind="current",
            contract_path=_contract(tmp_path / "contract.json"),
            fixture_path=_fixture(tmp_path / "fixture.json"),
            entry_inventory_path=_inventory(tmp_path / "inventory.json"),
            runtime_root=ROOT,
            output_path=tmp_path / "observations.json",
        )


@pytest.mark.parametrize(
    ("configured_phase", "expected_phase"),
    [
        ("candidate_behavior", "candidate_behavior"),
        ("product_operation_performance", "product_operation_performance"),
        (None, "candidate_behavior"),
    ],
)
def test_current_harness_uses_allowed_outer_runner_phase_in_success_payload(
    configured_phase: str | None,
    expected_phase: str,
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if configured_phase is None:
        monkeypatch.delenv(
            "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
            raising=False,
        )
    else:
        monkeypatch.setenv(
            "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
            configured_phase,
        )

    class FakeProbe:
        window = real_main_window

        @staticmethod
        def environment_evidence():
            return {
                "backend": "postgres_staging",
                "production": False,
                "dangerous_actions_isolated": True,
                "runtime_binding": _git_binding(),
            }

        @staticmethod
        def available_views():
            return ["flow"]

        @staticmethod
        def available_imports():
            return []

        @staticmethod
        def close():
            return None

    monkeypatch.setattr(harness, "_build_current_probe", lambda _context, _app: FakeProbe())
    output = tmp_path / "observations.json"

    payload = harness.run_harness(
        kind="current",
        contract_path=_contract(tmp_path / "contract.json"),
        fixture_path=_fixture(tmp_path / "fixture.json"),
        entry_inventory_path=_inventory(tmp_path / "inventory.json"),
        runtime_root=ROOT,
        output_path=output,
    )

    assert payload["evidence_phase"] == expected_phase
    assert json.loads(output.read_text(encoding="utf-8"))["evidence_phase"] == expected_phase


def test_current_harness_failure_envelope_uses_allowed_outer_runner_phase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
        "product_operation_performance",
    )
    monkeypatch.setattr(
        harness,
        "run_harness",
        lambda **_kwargs: (_ for _ in ()).throw(harness.HarnessError("focused failure")),
    )
    output = tmp_path / "observations.json"

    exit_code = harness.main(
        [
            "--kind",
            "current",
            "--contract",
            str(_contract(tmp_path / "contract.json")),
            "--entry-inventory",
            str(_inventory(tmp_path / "inventory.json")),
            "--runtime-root",
            str(ROOT),
            "--fixture",
            str(_fixture(tmp_path / "fixture.json")),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 1
    assert (
        json.loads(output.read_text(encoding="utf-8"))["evidence_phase"]
        == "product_operation_performance"
    )


def test_current_harness_rejects_unknown_outer_runner_phase(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
        "terminal",
    )

    with pytest.raises(
        harness.HarnessError,
        match="COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
    ):
        harness.run_harness(
            kind="current",
            contract_path=_contract(tmp_path / "contract.json"),
            fixture_path=_fixture(tmp_path / "fixture.json"),
            entry_inventory_path=_inventory(tmp_path / "inventory.json"),
            runtime_root=ROOT,
            output_path=tmp_path / "observations.json",
        )


def test_current_probe_reuses_loopback_cloud_runtime_driver(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import phase9_full_cloud_authority_ui_driver as authority

    values = {
        "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN": "token-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID": "session-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID": "account-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B": "token-b",
        "COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID_B": "session-b",
        "COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID_B": "account-b",
        "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN": "token-denied",
        "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_SESSION_ID": "session-denied",
        "COSTFLOW_PRODUCT_BEHAVIOR_DENIED_ACCOUNT_ID": "account-denied",
        "COSTFLOW_PRODUCT_BEHAVIOR_ORG_ID": "org-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID": "project-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL": "http://127.0.0.1:51823",
        "COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_URL": "http://127.0.0.1:51823",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("COSTFLOW_PRODUCT_BEHAVIOR_HTTPS_PROXY", raising=False)

    observed: dict[str, object] = {}
    runtime = object()

    class FakeFactory:
        def __init__(self, app) -> None:
            observed["app"] = app

        def build(self, **kwargs):
            observed.setdefault("builds", []).append(dict(kwargs))
            account_id = kwargs["account"].account_id
            observed.setdefault("events", []).append(f"build:{account_id}")

            def load_view(view_key, *, reuse_inflight=False):
                observed["events"].append(f"await:{account_id}:{view_key}:{reuse_inflight}")
                return object()

            return SimpleNamespace(
                window=real_main_window,
                close=lambda: None,
                load_view=load_view,
                runtime=runtime,
            )

        def close(self) -> None:
            observed["closed"] = True

    monkeypatch.setattr(authority, "DesktopFactory", FakeFactory)
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )

    probe = harness._build_current_probe(context, QApplication.instance())
    first_build, second_build = observed["builds"]
    contract = first_build["contract"]

    assert contract.api_url == "http://127.0.0.1:51823"
    assert contract.org_id == "org-a"
    assert contract.project_id == "project-a"
    assert first_build["cache_path"] == tmp_path / "verified-cloud-snapshot.json"
    assert second_build["account"].account_id == "account-b"
    assert second_build["cache_path"] == (
        tmp_path / "second-client" / "verified-cloud-snapshot.json"
    )
    assert observed["events"] == [
        "build:account-a",
        "await:account-a:flow:True",
        "build:account-b",
        "await:account-b:flow:True",
    ]
    assert probe._runtime is runtime
    assert probe.environment_evidence()["backend"] == "postgres_staging"
    probe.close()
    assert observed["closed"] is True


def test_import_csv_export_readback_uses_real_toolbar_action(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    state = {"visible_record_ids": ["row-a", "row-b"]}
    authoritative_rows = [{"value": "1"}, {"value": "2"}]
    monkeypatch.setattr(
        real_main_window,
        "_v2_grid_export_rows",
        lambda: list(authoritative_rows),
    )

    def export_csv(mode: str) -> None:
        assert mode == "csv"
        from PyQt6.QtWidgets import QFileDialog

        path, _filter = QFileDialog.getSaveFileName()
        Path(path).write_text("value\n1\n2\n", encoding="utf-8-sig")

    monkeypatch.setattr(real_main_window, "export_data", export_csv)

    assert probe._import_readback_view("project_budget") == "cost_summary"
    receipt = probe._export_import_readback("project_budget", state)

    assert receipt["record_ids"] == ["row-a", "row-b"]
    assert receipt["row_count"] == 2
    assert len(receipt["canonical_rows_sha256"]) == 64
    assert (tmp_path / "project_budget-terminal-export.csv").is_file()


def test_import_second_client_readback_loads_real_authority_view(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: list[str] = []
    second = SimpleNamespace(
        window=real_main_window,
        load_view=lambda view: (
            loaded.append(view)
            or SimpleNamespace(
                projection_revision="view-revision-12",
                content_hash="a" * 64,
            )
        ),
    )
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        second_desktop=second,
    )
    monkeypatch.setattr(
        "scripts.phase9_full_cloud_authority_ui_driver._second_client_import_revision",
        lambda *_args, **_kwargs: 12,
    )
    monkeypatch.setattr(
        probe,
        "_grid_state",
        lambda window=None: {
            "visible_record_ids": ["row-a"],
            "visible_count": 1,
            "visible_column_ids": [],
            "view_mode": "flow",
            "totals": {},
        },
    )

    state = probe._second_client_import_readback(
        "source_speed_lark",
        {"revision": 12, "source_key": "speed_lark"},
        {
            "authority_revision": "view-revision-12",
            "authority_content_hash": "a" * 64,
        },
    )

    assert loaded == ["flow"]
    assert state["visible_record_ids"] == ["row-a"]
    assert state["authority_revision"] == 12
    assert state["view_revision"] == "view-revision-12"
    assert state["authority_content_hash"] == "a" * 64


def test_import_primary_readback_refreshes_same_authority_view(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested: list[ViewMode] = []
    awaited: list[str] = []
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    real_main_window._v2_view_mode = ViewMode.FLOW
    monkeypatch.setattr(
        real_main_window,
        "_v2_request_authoritative_view",
        lambda mode: requested.append(mode) or True,
    )
    monkeypatch.setattr(
        probe,
        "_await_authoritative_view",
        lambda view: awaited.append(view),
    )
    monkeypatch.setattr(
        probe,
        "_grid_state",
        lambda: {
            "visible_record_ids": ["row-a"],
            "visible_count": 1,
            "visible_column_ids": [],
            "view_mode": "flow",
            "totals": {},
        },
    )
    monkeypatch.setattr(
        probe,
        "_revision_and_hash",
        lambda: ("view-revision-13", "b" * 64),
    )

    state = probe._load_primary_import_view("source_ramp")

    assert requested == [ViewMode.FLOW]
    assert awaited == ["flow"]
    assert state["authority_revision"] == "view-revision-13"
    assert state["authority_content_hash"] == "b" * 64


def test_off_process_import_drains_projection_jobs_before_stable_readback(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import phase9_full_cloud_authority_ui_driver as authority_driver
    from scripts import phase9_semantic_parity_cloud_adapter as cloud

    context = harness.HarnessContext(
        kind="current",
        phase="candidate_behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["off_process_cost"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    fixture_path = tmp_path / "off-process.xlsx"
    fixture_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        probe,
        "_fixture_for_import",
        lambda _import_type: harness.ProductImportFixture(
            "off_process_cost",
            fixture_path,
            "a" * 64,
            "incremental",
        ),
    )
    monkeypatch.setattr(probe, "_await_current_permission_snapshot", lambda: None)
    monkeypatch.setattr(
        probe,
        "_grid_state",
        lambda window=None: {
            "visible_record_ids": ["off-process-1"],
            "visible_count": 1,
            "visible_column_ids": [],
            "view_mode": "off_process_cost",
            "totals": {},
        },
    )
    real_main_window._v2_on_business_import_preview = lambda *_args: None
    real_main_window._v2_on_business_import_confirmed = lambda *_args: None
    lifecycle: list[str] = []

    def invoke(window, _fixture) -> None:
        receipt = {
            "run_id": "off-process-run",
            "operation_id": "off-process-operation",
            "revision": 7,
            "audit_id": "off-process-audit",
            "entity_type": "off_process_cost",
        }
        window._v2_on_business_import_preview(None, receipt)
        QMessageBox.question(window, "confirm", "confirm")
        lifecycle.append("confirmed")
        window._v2_on_business_import_confirmed(None, receipt)

    monkeypatch.setattr(authority_driver, "invoke_import_ui_entry", invoke)
    monkeypatch.setenv(
        "COSTFLOW_SEMANTIC_CLOUD_DSN",
        "postgresql://127.0.0.1/costflow_semantic_test",
    )
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN", "token")
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID", "session")

    def job(name, job_type, status="queued", revision=None):
        return {
            "job_id": f"job-{name}",
            "operation_id": f"off-process-run:{name}",
            "job_type": job_type,
            "status": status,
            "output_revision": revision,
        }

    fingerprint = job("fingerprint", "fingerprint_source_rows")
    split = job("split", "rebuild_split_rows")
    project = job("project", "recalculate_project_rollups")
    snapshots = [
        [fingerprint],
        [job("fingerprint", "fingerprint_source_rows", "succeeded", 1), split],
        [
            job("fingerprint", "fingerprint_source_rows", "succeeded", 1),
            job("split", "rebuild_split_rows", "succeeded", 2),
            project,
        ],
        [
            job("fingerprint", "fingerprint_source_rows", "succeeded", 1),
            job("split", "rebuild_split_rows", "succeeded", 2),
            job("project", "recalculate_project_rollups", "succeeded", 3),
        ],
    ]
    active_run_once = False

    def execute_jobs(*, job_ids, **_kwargs):
        nonlocal active_run_once
        assert not active_run_once
        active_run_once = True
        lifecycle.append(f"run_once:{job_ids[0]}")
        snapshots.pop(0)
        active_run_once = False
        return [{"job_id": job_ids[0], "status": "succeeded"}]

    def read_jobs(_dsn, *, run_id):
        assert run_id == "off-process-operation"
        return snapshots[0]

    monkeypatch.setattr(cloud, "_read_operation_jobs", read_jobs)
    monkeypatch.setattr(cloud, "_execute_target_jobs", execute_jobs)
    monkeypatch.setattr(
        probe,
        "_load_primary_import_view",
        lambda _import_type: (
            lifecycle.append("primary_readback")
            or {
                "visible_record_ids": ["off-process-1"],
                "authority_revision": "off_process_cost:3",
                "authority_content_hash": "b" * 64,
            }
        ),
    )
    monkeypatch.setattr(
        probe,
        "_export_import_readback",
        lambda _import_type, _state: (
            lifecycle.append("export_readback")
            or {
                "record_ids": ["off-process-1"],
                "row_count": 1,
                "canonical_rows_sha256": "c" * 64,
            }
        ),
    )
    monkeypatch.setattr(
        probe,
        "_second_client_import_readback",
        lambda *_args: (
            lifecycle.append("second_client_readback") or {"visible_record_ids": ["off-process-1"]}
        ),
    )

    result = probe._execute_import_roundtrip("off_process_cost")

    assert result["visible_record_ids"] == ["off-process-1"]
    assert lifecycle == [
        "confirmed",
        "run_once:job-fingerprint",
        "run_once:job-split",
        "run_once:job-project",
        "primary_readback",
        "export_readback",
        "second_client_readback",
    ]


def test_unresolved_preflight_closes_real_probe_before_failing(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = False

    class FakeProbe:
        window = real_main_window

        @staticmethod
        def environment_evidence():
            return {
                "backend": "postgres_staging",
                "production": False,
                "dangerous_actions_isolated": True,
                "runtime_binding": _git_binding(),
            }

        @staticmethod
        def available_views():
            return ["flow"]

        @staticmethod
        def available_imports():
            return []

        @staticmethod
        def operation_binding(_operation):
            raise harness.HarnessError("unresolved")

        @staticmethod
        def can_capture_scenario(_scenario):
            return False

        @staticmethod
        def scenario_binding(_scenario):
            raise harness.HarnessError("unresolved")

        def close(self):
            nonlocal closed
            closed = True

    monkeypatch.setattr(harness, "_build_current_probe", lambda _context, _app: FakeProbe())
    inventory = json.loads(_inventory(tmp_path / "inventory.json").read_text())
    inventory["operations"] = [
        {
            "operation_id": "view:flow:enter",
            "scenario_id": "view.flow.structure",
            "source": "contract_view_operation",
        }
    ]
    _write_json(tmp_path / "inventory.json", inventory)

    with pytest.raises(harness.HarnessError, match="view:flow:enter"):
        harness.run_harness(
            kind="current",
            contract_path=_contract(tmp_path / "contract.json"),
            fixture_path=_fixture(tmp_path / "fixture.json"),
            entry_inventory_path=tmp_path / "inventory.json",
            runtime_root=ROOT,
            output_path=tmp_path / "observations.json",
        )

    assert closed is True


def test_contract_view_and_scenario_preflight_bindings_are_complete(
    real_main_window,
    tmp_path: Path,
) -> None:
    contract = json.loads(
        (ROOT / "scripts/product_behavior_parity_contract_v1.json").read_text(encoding="utf-8")
    )
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract=contract,
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    not_applicable = {
        (view, operation)
        for row in contract["not_applicable_view_operations"]
        for view in row["views"]
        for operation in row["operations"]
    }

    for view in contract["required_views"]:
        for operation in (
            "enter",
            "filter",
            "search",
            "sort",
            "expand",
            "column_display",
            "create",
            "edit",
            "delete",
            "restore",
            "refresh",
            "export",
        ):
            if (view, operation) in not_applicable:
                continue
            binding = probe.operation_binding({"operation_id": f"view:{view}:{operation}"})
            assert binding["target"] is not None
            assert binding["interaction"]["kind"] != "inspect"

    for scenario in harness._expanded_scenarios(contract):
        assert probe.scenario_binding(scenario)["target"] is not None
        assert probe.can_capture_scenario(scenario) is True


def test_static_inventory_without_runtime_label_uses_source_hierarchy(
    real_main_window,
    tmp_path: Path,
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    operation = {
        "source": "static_inventory",
        "inventory_id": "static:context_menu:main_window:copy",
        "operation_id": "inventory:static:context_menu:main_window:copy",
        "static_category": "context_menu",
        "static_attributes": {
            "path": "costflow/app/main_window.py",
            "owner": "MainWindow.show_table_context_menu",
            "definition": "Call(addAction)",
        },
    }

    binding = probe.operation_binding(operation)

    assert binding["target"] is real_main_window
    assert binding["interaction"] == {
        "kind": "source_hierarchy",
        "source": str((ROOT / "costflow/app/main_window.py").resolve()),
        "owner": "MainWindow.show_table_context_menu",
        "definition": "Call(addAction)",
    }
    assert binding["inventory_hierarchy"] == {
        "path": "costflow/app/main_window.py",
        "owner": "MainWindow.show_table_context_menu",
        "category": "context_menu",
    }


def test_static_binding_skips_deleted_qt_wrappers(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PyQt6 import sip
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton

    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    stale = QPushButton()
    sip.delete(stale)
    live = QPushButton(real_main_window)
    live.setObjectName("live-static-control")

    def find_children(kind):
        if kind is QAbstractButton:
            return [stale, live]
        if kind is QAction:
            return []
        return []

    monkeypatch.setattr(real_main_window, "findChildren", find_children)
    operation = {
        "source": "static_inventory",
        "inventory_id": "static:button:main_window:live",
        "operation_id": "inventory:static:button:main_window:live",
        "static_category": "button",
        "static_attributes": {
            "action_id": "",
            "object_name": "live-static-control",
            "label_or_key": "",
            "translation_key": "",
        },
    }

    binding = probe.operation_binding(operation)

    assert binding["target"] is live


def test_static_binding_re_resolves_after_cached_qaction_is_deleted(
    real_main_window,
    tmp_path: Path,
) -> None:
    from PyQt6 import sip
    from PyQt6.QtGui import QAction

    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    operation = {
        "source": "static_inventory",
        "inventory_id": "static:qaction:stable:terminal.rebuilt:occurrence-1",
        "operation_id": "inventory:static:qaction:stable:terminal.rebuilt:occurrence-1",
        "static_category": "qaction",
        "static_attributes": {
            "owner": "MainWindow",
            "action_id": "terminal.rebuilt",
            "path": "costflow/app/main_window.py",
            "definition": "setProperty('costflow_action_id', 'terminal.rebuilt')",
        },
    }
    original = QAction("Original", real_main_window)
    original.setProperty("costflow_action_id", "terminal.rebuilt")
    real_main_window.addAction(original)

    assert probe.operation_binding(operation)["target"] is original

    sip.delete(original)
    replacement = QAction("Replacement", real_main_window)
    replacement.setProperty("costflow_action_id", "terminal.rebuilt")
    real_main_window.addAction(replacement)

    assert probe.operation_binding(operation)["target"] is replacement


def test_static_source_hierarchy_is_not_counted_as_runtime_pass() -> None:
    operation = {"source": "static_inventory"}

    assert (
        harness._metadata_only_runtime_error(
            operation,
            {"interaction": {"kind": "source_hierarchy"}},
        )
        == "static_inventory_runtime_operation_unresolved"
    )
    assert (
        harness._metadata_only_runtime_error(
            operation,
            {"interaction": {"kind": "click"}},
        )
        == ""
    )


def test_structured_scenario_readback_uses_executed_view_operation_states(
    real_main_window,
    tmp_path: Path,
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={
            "not_applicable_operations": [
                {
                    "operation_id": f"view:flow:{operation}",
                    "reason": "confirmed read-only derived-view operation",
                    "user_instruction_ref": "confirmed-read-only-derived-view-crud",
                }
                for operation in ("create", "delete", "restore")
            ]
        },
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    state = probe._grid_state()
    for operation in ("filter", "search", "sort", "expand", "column_display"):
        probe._operation_states[f"view:flow:{operation}"] = dict(state)

    observed = probe.capture_scenario_state({"id": "view.flow.filter_query_sort"})

    assert observed["operations"]["filter"] == state
    assert observed["operations"]["query"] == state
    assert observed["operations"]["sort"] == state
    assert observed["operations"]["expand"] == state
    assert observed["operations"]["column_display"] == state
    for operation in ("edit", "refresh"):
        probe._operation_states[f"view:flow:{operation}"] = dict(state)

    crud = probe.capture_scenario_state({"id": "view.flow.crud_refresh"})

    assert crud["supported_actions"] == ["edit", "refresh"]
    assert crud["operations"]["create"]["classification"] == "NOT_APPLICABLE"


def test_import_fixture_requires_exact_declared_sha(
    real_main_window,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = tmp_path / "fixture.xlsx"
    fixture.write_bytes(b"not-the-declared-fixture")
    scenario = tmp_path / "scenario.json"
    _write_json(
        scenario,
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": str(fixture),
                    "sha256": "0" * 64,
                }
            ]
        },
    )
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO", str(scenario))
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    with pytest.raises(harness.HarnessError, match="hash-bound import fixture mismatched"):
        probe._fixture_for_import("source_speed_lark")


def test_import_fixture_resolves_manifest_and_file_from_runtime_root(
    real_main_window,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture_dir = tmp_path / "bound-fixtures"
    fixture_dir.mkdir()
    fixture = fixture_dir / "source.xlsx"
    fixture.write_bytes(b"repo-root-bound-import")
    scenario = fixture_dir / "scenario.json"
    _write_json(
        scenario,
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": "source.xlsx",
                    "sha256": harness._sha256(fixture),
                    "import_mode": "incremental",
                }
            ]
        },
    )
    relative_manifest = scenario.resolve().relative_to(ROOT.resolve(), walk_up=True)
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO",
        str(relative_manifest),
    )
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    bound = probe._fixture_for_import("source_speed_lark")

    assert bound.path == fixture.resolve()


def test_terminal_import_confirm_state_uses_source_batch_only_for_source_rows() -> None:
    assert harness._import_confirm_state(
        "source_speed_lark",
        {"operation_id": "op-source", "source_batch_id": "batch-1"},
    ) == {"operation_id": "op-source", "source_batch_id": "batch-1"}
    assert harness._import_confirm_state(
        "project_area",
        {
            "operation_id": "op-area",
            "audit_id": "audit-area",
            "entity_type": "project_area",
        },
    ) == {
        "operation_id": "op-area",
        "audit_id": "audit-area",
        "entity_type": "project_area",
    }


def test_terminal_import_confirm_state_rejects_wrong_receipt_identity() -> None:
    with pytest.raises(harness.HarnessError, match="source import receipt lacks batch"):
        harness._import_confirm_state(
            "source_ramp",
            {"operation_id": "op-ramp", "audit_id": "audit-ramp"},
        )
    with pytest.raises(harness.HarnessError, match="business import receipt lacks audit"):
        harness._import_confirm_state(
            "project_area",
            {"operation_id": "op-area", "source_batch_id": "batch-area"},
        )


def test_current_import_permission_snapshot_is_warmed_before_entry(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[str, ...], bool]] = []
    snapshot = object()
    real_main_window._v2_permission_snapshot_state = "ready"
    real_main_window._v2_permission_snapshot_request = (
        "account-a",
        ("S0014",),
        0,
        "session-a",
    )
    real_main_window._v2_permission_snapshot = snapshot

    def prefetch(project_uids=(), *, force: bool = False) -> bool:
        calls.append((tuple(project_uids), force))
        return True

    monkeypatch.setattr(
        real_main_window,
        "_v2_prefetch_business_permissions",
        prefetch,
    )
    monkeypatch.setattr(
        real_main_window,
        "_v2_permission_snapshot_is_current",
        lambda candidate, *, user_id, project_uids: (
            candidate is snapshot and user_id == "account-a" and project_uids == ("S0014",)
        ),
    )
    context = harness.HarnessContext(
        kind="current",
        phase="candidate_behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    probe._await_current_permission_snapshot()

    assert calls == [((), True)]


def test_i18n_terminal_uses_real_retranslate_entry(real_main_window, tmp_path: Path) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    observed = probe.capture_scenario_state({"id": "i18n.zh_en"})

    assert observed["replacement_character_count"] == 0


def test_terminal_reads_published_validated_snapshot_shape(
    real_main_window, tmp_path: Path
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        scope=SimpleNamespace(view_key="flow"),
        revision="revision-7",
        projection_revision="projection-8",
        content_hash="a" * 64,
    )

    probe._await_authoritative_view("flow")

    assert harness._published_snapshot_scope(real_main_window._v2_cloud_snapshot).view_key == "flow"
    assert probe._revision_and_hash() == ("projection-8", "a" * 64)
    assert real_main_window._v2_skip_cloud_change_listener_once is True


def test_prepare_operation_skips_listener_for_static_action(
    real_main_window,
    tmp_path: Path,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    real_main_window._v2_skip_cloud_change_listener_once = False

    probe.prepare_operation(
        {"operation_id": ("inventory:static:qaction:stable:splits.hide:occurrence-1")}
    )

    assert real_main_window._v2_skip_cloud_change_listener_once is True


def test_terminal_drains_completed_worker_signal_at_timeout_boundary(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    real_main_window._v2_cloud_snapshot = None
    real_main_window._v2_cloud_active_mutation = None
    real_main_window._v2_cloud_snapshot_worker = SimpleNamespace(isRunning=lambda: False)
    process_events_calls = 0

    def process_events(*_args) -> None:
        nonlocal process_events_calls
        process_events_calls += 1
        if process_events_calls == 2:
            real_main_window._v2_cloud_snapshot = SimpleNamespace(
                scope=SimpleNamespace(view_key="flow")
            )

    monkeypatch.setattr(QApplication, "processEvents", process_events)
    monkeypatch.setattr(harness.time, "monotonic", lambda: 10.0)
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS", "0")

    probe._await_authoritative_view("flow")

    assert process_events_calls == 2


def test_terminal_waits_for_active_mutation_before_reentering_current_view(
    real_main_window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    real_main_window._v2_cloud_snapshot = SimpleNamespace(scope=SimpleNamespace(view_key="flow"))
    real_main_window._v2_view_mode = ViewMode.FLOW
    real_main_window._v2_cloud_active_mutation = object()
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS", "1")
    QTimer.singleShot(
        10,
        lambda: setattr(real_main_window, "_v2_cloud_active_mutation", None),
    )

    probe.prepare_operation(
        {
            "operation_id": "view:flow:enter",
        }
    )

    assert real_main_window._v2_cloud_active_mutation is None


def test_terminal_uses_cloud_row_key_when_record_id_is_local_sentinel() -> None:
    row = GridRow(
        row_id="project:project-a",
        record_id=-1,
        level=0,
        raw_cells={"project_uid": "project-a"},
    )

    assert harness._record_id(row) == "project:project-a"


def test_old_reference_link_scenario_uses_the_legacy_row_entry(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import webbrowser

    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    url = "https://example.invalid/reference-row"
    real_main_window._v2_view_mode = ViewMode.FLOW
    real_main_window._v2_dyn_grid.apply_authoritative_rows(
        rows=[
            GridRow(
                row_id="reference-row",
                record_id=1,
                level=0,
                cells={"source_key": "speed_lark", "url": url},
                raw_cells={"source_key": "speed_lark", "url": url},
            )
        ],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    invoked: list[int] = []

    def open_link(row: int) -> None:
        invoked.append(row)
        webbrowser.open(url)

    monkeypatch.setattr(real_main_window, "open_link", open_link)

    observed = probe.capture_scenario_state({"id": "links.dispatch"})

    assert invoked == [0]
    assert observed["speed_lark"] == [url]
    assert observed["dispatched"] == [url]


def test_permission_terminal_executes_visible_denied_mutation_path(
    real_main_window, tmp_path: Path, monkeypatch
) -> None:
    fixture = {
        "permission_probe_mutation": {
            "operation": "upsert",
            "entity_type": "ai_cost_analysis",
            "entity_id": "permission-probe-{run_id}",
            "expected_revision": "0",
            "payload": {"project_id": "project-a"},
            "idempotency_key": "permission-probe-{run_id}",
            "client_mutation_id": "permission-probe-{run_id}",
        }
    }
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture=fixture,
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        permission_runtime=object(),
    )
    original_runtime = object()
    real_main_window._v2_cloud_runtime = original_runtime
    real_main_window._v2_cloud_snapshot = SimpleNamespace(scope=SimpleNamespace(view_key="flow"))
    real_main_window._v2_view_mode = ViewMode.FLOW

    def deny(**_kwargs):
        assert real_main_window._v2_cloud_runtime is probe._permission_runtime
        real_main_window._v2_cloud_last_mutation_error = "permission denied"
        real_main_window.lbl_table_hint.setText("Cloud edit failed: permission denied")
        return True

    monkeypatch.setattr(real_main_window, "_v2_submit_authoritative_action", deny)

    observed = probe.capture_scenario_state({"id": "permissions.failures"})

    assert observed["failure_messages"] == ["Cloud edit failed: permission denied"]
    assert real_main_window._v2_cloud_runtime is original_runtime


def test_sse_terminal_uses_real_runtime_mutation_and_preserves_grid_state(
    real_main_window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = {
        "sse_probe_mutations": [
            {
                "request": {
                    "operation": "upsert",
                    "entity_type": "ai_cost_analysis",
                    "entity_id": "sse-probe-{run_id}",
                    "expected_revision": "0",
                    "payload": {"project_id": "project-a"},
                    "idempotency_key": "sse-probe-{run_id}",
                    "client_mutation_id": "sse-probe-{run_id}",
                }
            }
        ]
    }

    class Runtime:
        def submit_mutation(self, _command):
            real_main_window._v2_cloud_snapshot = SimpleNamespace(
                revision="r2",
                manifest=SimpleNamespace(revision="r2", content_hash="hash-r2"),
            )
            return SimpleNamespace(event_sequence=2)

    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture=fixture,
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        runtime=Runtime(),
    )
    real_main_window._v2_view_mode = ViewMode.FLOW
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        revision="r1",
        manifest=SimpleNamespace(revision="r1", content_hash="hash-r1"),
    )
    real_main_window._v2_dyn_grid.apply_authoritative_rows(
        rows=[
            GridRow(
                row_id="row-1",
                record_id=1,
                level=0,
                cells={"request_no": "R-1"},
                raw_cells={"request_no": "R-1"},
            )
        ],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    real_main_window._v2_grid_header_filters = {"cost_code": SimpleNamespace(selected_values=None)}
    listener = SimpleNamespace(isRunning=lambda: True)
    revalidation_events: list[object] = []

    def request_authoritative_view(mode) -> bool:
        revalidation_events.append(
            (
                "request",
                mode,
                real_main_window.__dict__.get("_v2_skip_cloud_change_listener_once"),
            )
        )
        real_main_window._v2_cloud_change_worker = listener
        return True

    def await_authoritative_view(view, *, enable_change_listener=False) -> None:
        revalidation_events.append(("await", view, enable_change_listener))

    real_main_window._v2_skip_cloud_change_listener_once = True
    monkeypatch.setattr(
        real_main_window,
        "_v2_request_authoritative_view",
        request_authoritative_view,
    )
    monkeypatch.setattr(
        probe,
        "_await_authoritative_view",
        await_authoritative_view,
    )

    observed = probe.capture_scenario_state({"id": "cloud.sse_state_preservation"})

    assert revalidation_events == [
        ("await", "flow", False),
        ("request", ViewMode.FLOW, False),
        ("await", "flow", True),
    ]
    assert real_main_window._v2_cloud_change_worker is listener
    assert observed["revision"] == "r2"
    assert observed["selection_before"] == observed["selection_after"] == ["1"]
    assert observed["empty_race"]["old_result_retained_while_loading"] is True


def test_import_fixture_is_bound_without_current_runtime_driver(
    real_main_window,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = tmp_path / "fixture.xlsx"
    fixture.write_bytes(b"exact-product-import-fixture")
    declared = harness._sha256(fixture)
    scenario = tmp_path / "scenario.json"
    _write_json(
        scenario,
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": str(fixture),
                    "sha256": declared,
                    "import_mode": "incremental",
                }
            ]
        },
    )
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO", str(scenario))
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    bound = probe._fixture_for_import("source_speed_lark")

    assert bound == harness.ProductImportFixture(
        import_type="source_speed_lark",
        path=fixture.resolve(),
        sha256=declared,
        import_mode="incremental",
    )


def test_import_fixture_manifest_can_be_bound_by_terminal_fixture(
    real_main_window,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = tmp_path / "fixture.xlsx"
    fixture.write_bytes(b"fixture-manifest-binding")
    scenario = _write_json(
        tmp_path / "scenario.json",
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": fixture.name,
                    "sha256": harness._sha256(fixture),
                }
            ]
        },
    )
    monkeypatch.delenv("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO", raising=False)
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={"import_fixture_manifest": str(scenario)},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    assert probe._fixture_for_import("source_speed_lark").path == fixture.resolve()


def test_old_runtime_binding_is_fixed_to_confirmed_2_1_27() -> None:
    with pytest.raises(harness.HarnessError, match="old runtime binding mismatch"):
        harness._runtime_binding(kind="old", runtime_root=ROOT, inventory={})

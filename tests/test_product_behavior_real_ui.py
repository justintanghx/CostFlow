from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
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


@pytest.mark.timeout(20)
@pytest.mark.skipif(os.name != "nt", reason="Windows named-mutex terminal")
def test_close_with_blocked_cloud_http_exits_and_releases_single_instance_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A confirmed close must end Qt and release the real single-instance mutex."""

    import sys
    import textwrap

    from costflow.services import single_instance as single_instance_module

    app_id = f"CostFlow.ExitCanary.{uuid.uuid4().hex}"
    pid_path = tmp_path / "single-instance.pid"
    child_root = tmp_path / "child-root"
    child_root.mkdir()
    monkeypatch.setattr(
        single_instance_module,
        "_pid_path",
        lambda _app_id: str(pid_path),
    )
    child_code = textwrap.dedent(
        r"""
        import json
        import socket
        import sys
        import threading

        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication

        from costflow.app.main_window import MainWindow
        from costflow.services import single_instance as single_instance_module
        from costflow.services.cloud_runtime import (
            CloudScope,
            HttpCloudRuntime,
            HttpxCloudRuntimeAdapter,
            SessionReady,
        )
        from costflow.workers.cloud_runtime_worker import CloudSnapshotWorker

        app_id = sys.argv[1]
        pid_path = sys.argv[2]
        child_root = sys.argv[3]
        single_instance_module._pid_path = lambda _app_id: pid_path

        app = QApplication([])
        app.setQuitOnLastWindowClosed(True)
        guard = single_instance_module.SingleInstanceGuard(app_id)
        assert guard.try_acquire()
        app._costflow_single_instance = guard

        MainWindow.script_dir = lambda self: child_root
        window = MainWindow()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        request_started = threading.Event()
        release_server = threading.Event()

        def blocked_server() -> None:
            connection = None
            try:
                connection, _address = listener.accept()
                connection.settimeout(0.2)
                request = b""
                while b"\r\n\r\n" not in request:
                    try:
                        chunk = connection.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return
                    request += chunk
                request_started.set()
                release_server.wait(10)
            finally:
                if connection is not None:
                    try:
                        connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    connection.close()
                listener.close()

        server_thread = threading.Thread(
            target=blocked_server,
            name="costflow-exit-canary-server",
            daemon=True,
        )
        server_thread.start()
        adapter = HttpxCloudRuntimeAdapter(
            base_url=f"http://127.0.0.1:{port}",
            token_provider=lambda: "test-token",
            session_id_provider=lambda: "test-session",
            session_registrar=lambda: SessionReady("user", "session", True),
            timeout_seconds=30.0,
        )
        runtime = HttpCloudRuntime(adapter)
        scope = CloudScope("user", "org", "project", "flow")

        class BlockingSnapshotState:
            def load(self, runtime, scope, *, generation):
                del generation
                return runtime._adapter.fetch_snapshot_manifest(scope)

        worker = CloudSnapshotWorker(
            state=BlockingSnapshotState(),
            runtime=runtime,
            scope=scope,
            generation=1,
        )
        window._v2_cloud_runtime = runtime
        window._v2_cloud_workers = [worker]
        window.show()
        worker.start()
        assert request_started.wait(3)
        print("COSTFLOW_EXIT_CANARY_READY", flush=True)

        QTimer.singleShot(0, window.close)
        QTimer.singleShot(3000, lambda: app.exit(72))
        app_rc = app.exec()
        terminal = {
            "app_rc": int(app_rc),
            "worker_running": bool(worker.isRunning()),
            "window_visible": bool(window.isVisible()),
            "close_retry_scheduled": bool(
                getattr(window, "_v2_close_retry_scheduled", False)
            ),
        }
        print(
            "COSTFLOW_EXIT_CANARY_TERMINAL "
            + json.dumps(terminal, sort_keys=True),
            flush=True,
        )
        release_server.set()
        worker.wait(3000)
        server_thread.join(2)
        raise SystemExit(app_rc)
        """
    )
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTEST_CURRENT_TEST"] = "blocked-http-exit-canary"
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            child_code,
            app_id,
            str(pid_path),
            str(child_root),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    try:
        assert process.stdout is not None
        ready_line = process.stdout.readline().strip()
        assert ready_line == "COSTFLOW_EXIT_CANARY_READY"

        live_probe = single_instance_module.SingleInstanceGuard(app_id)
        try:
            assert live_probe.try_acquire() is False
        finally:
            live_probe.release()

        try:
            stdout_tail, stderr_text = process.communicate(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout_tail, stderr_text = process.communicate(timeout=5)
            pytest.fail(
                "close did not terminate the child process\n"
                f"stdout={stdout_tail!r}\nstderr={stderr_text!r}"
            )

        terminal_lines = [
            line.removeprefix("COSTFLOW_EXIT_CANARY_TERMINAL ")
            for line in stdout_tail.splitlines()
            if line.startswith("COSTFLOW_EXIT_CANARY_TERMINAL ")
        ]
        assert len(terminal_lines) == 1
        terminal = json.loads(terminal_lines[0])
        assert process.returncode == 0, (
            f"close required watchdog or crashed: rc={process.returncode}; "
            f"terminal={terminal}; stderr={stderr_text!r}"
        )
        assert terminal == {
            "app_rc": 0,
            "worker_running": False,
            "window_visible": False,
            "close_retry_scheduled": False,
        }

        post_exit_probe = single_instance_module.SingleInstanceGuard(app_id)
        try:
            assert post_exit_probe.try_acquire() is True
        finally:
            post_exit_probe.release()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)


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

    expected = {"expand": "grid.splits.open_parents"}
    for operation, control_id in expected.items():
        binding = probe.operation_binding({"operation_id": f"view:project_info:{operation}"})
        assert binding["control_id"] == control_id
        assert harness._belongs_to_window(binding["target"], real_main_window)

    original_language = i18n.current_language()
    try:
        i18n.set_language("en")
        real_main_window._v2_top_toolbar.retranslate()
        binding = probe.operation_binding({"operation_id": "view:project_info:expand"})
        assert binding["target"].text() == "Open All Split Rows of Current Project"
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


def test_real_search_entry_changes_runtime_results(
    real_main_window,
    tmp_path: Path,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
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
    rows = [
        GridRow(
            row_id="flow-beta",
            record_id=2,
            level=0,
            cells={"request_no": "Beta request", "payee": "Vendor B"},
            raw_cells={"request_no": "Beta request", "payee": "Vendor B"},
        ),
        GridRow(
            row_id="flow-alpha",
            record_id=1,
            level=0,
            cells={"request_no": "Alpha request", "payee": "Vendor A"},
            raw_cells={"request_no": "Alpha request", "payee": "Vendor A"},
        ),
    ]
    real_main_window._v2_view_mode = ViewMode.FLOW
    real_main_window._v2_dyn_grid.apply_authoritative_rows(
        rows=rows,
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    real_main_window._v2_base_grid_rows = list(rows)
    real_main_window._v2_grid_header_filters = {}
    real_main_window._v2_grid_header_sorts = {}
    real_main_window.show()
    QApplication.processEvents()

    search_binding = probe._binding_for("view:flow:search")
    search_interaction = search_binding["interaction"]
    assert search_interaction["query"]
    assert 0 < len(search_interaction["expected_matches"]) < search_interaction["total_cell_count"]
    _, search_state = harness._perform(search_binding, real_main_window)
    search_receipt = search_state["interaction_receipt"]
    assert search_interaction["kind"] == "search_query"
    assert search_receipt["before_match_count"] == 0
    assert search_receipt["after_match_count"] >= 1
    assert search_receipt["after_list_count"] == search_receipt["after_match_count"]
    assert search_receipt["after_position"] != search_receipt["before_position"]
    assert search_receipt["selected_position"] == search_interaction["selected_position"]
    assert search_receipt["selected_cell_match_observed"] is True
    assert search_receipt["all_matches_point_to_actual_cells"] is True
    assert search_receipt["state_change_observed"] is True

    real_main_window._v2_dyn_grid.apply_authoritative_rows(
        rows=[],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    real_main_window._v2_base_grid_rows = []
    incomplete_binding = probe._binding_for("view:flow:search")
    assert incomplete_binding["interaction"]["allow_empty_result"] is True
    assert incomplete_binding["interaction"]["authoritative_complete_result"] is True
    real_main_window._v2_cloud_flow_base_snapshot = SimpleNamespace(revision="r1")
    real_main_window._v2_cloud_flow_base_rows = []
    real_main_window._v2_cloud_flow_base_total_count = 0
    real_main_window._v2_cloud_flow_base_next_cursor = ""
    real_main_window._v2_cloud_flow_base_verified_complete = True
    empty_binding = probe._binding_for("view:flow:search")
    assert empty_binding["interaction"]["allow_empty_result"] is True
    assert empty_binding["interaction"]["authoritative_complete_result"] is False
    _, empty_state = harness._perform(empty_binding, real_main_window)
    empty_receipt = empty_state["interaction_receipt"]
    assert empty_receipt["after_match_count"] == 0
    assert empty_receipt["after_list_count"] == 1
    assert empty_receipt["empty_authoritative_result_observed"] is True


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
        "language.toggle",
        "manual_import.format_help",
        "manual_import.source_file",
        "panels.tools.open",
        "panels.download.open",
        "splits.hide",
        "splits.open_parents",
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
            QTimer.singleShot(5000, dialog.reject)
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
    assert async_elapsed < 3.0
    assert async_state["interaction_receipt"]["modal_observed"] is True
    assert (
        async_state["interaction_receipt"]["modal_object_name"] == "test_async_static_action_dialog"
    )
    assert QApplication.activeModalWidget() is None

    class AsyncUpdateService(QObject):
        checkFinished = pyqtSignal()
        checkFailed = pyqtSignal()

    update_service = AsyncUpdateService(real_main_window)
    update_action = QAction("Check for updates", real_main_window)
    update_action.setProperty("costflow_action_id", "update.check")

    def start_update_check() -> None:
        real_main_window._costflow_manual_update_checker = update_service
        QTimer.singleShot(25, update_service.checkFinished.emit)

    update_action.triggered.connect(start_update_check)
    _, update_state = harness._perform(
        {
            "target": update_action,
            "control_id": "update.check",
            "interaction": {"kind": "modal_cancel_trigger"},
        },
        real_main_window,
    )

    assert update_state["interaction_receipt"]["async_terminal_observed"] is True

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
    capsys: pytest.CaptureFixture[str],
) -> None:
    scenario_lifecycle: list[str] = []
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

        @staticmethod
        def prepare_operation(operation):
            scenario_lifecycle.append(f"prepare:{operation['operation_id']}")

        def scenario_binding(self, _scenario):
            scenario_lifecycle.append("binding:view.project_budget.structure")
            self._operation_progress_callback(
                {
                    "snapshot_scope": "flow",
                    "worker": {"running": True},
                    "http": {"request_count": 1, "wire_bytes": 200},
                    "session": {"fail_closed": False},
                    "qt_publication": {"revision": "flow:1:1"},
                }
            )
            return {
                "target": real_main_window,
                "control_id": "window.inspect",
                "semantic_control_id": "view.project_budget.structure",
                "interaction": {"kind": "inspect"},
            }

        @staticmethod
        def capture_scenario_state(_scenario):
            scenario_lifecycle.append("capture:view.project_budget.structure")
            return {"ready": True}

    probe = FakeProbe()
    monkeypatch.setattr(
        harness,
        "_build_current_probe",
        lambda _context, _app, **_kwargs: probe,
    )
    output = tmp_path / "observations.json"
    contract = _contract(tmp_path / "contract.json")
    contract_payload = json.loads(contract.read_text(encoding="utf-8"))
    contract_payload["runtime_scenarios"] = [
        {"id": "view.project_budget.structure", "required_state_paths": ["ready"]}
    ]
    _write_json(contract, contract_payload)
    performance_run = None
    if expected_phase == "product_operation_performance":
        ca_path = tmp_path / "ca.pem"
        ca_path.write_text("test-ca", encoding="utf-8")
        performance_run = harness.performance_invocation(
            run_index=1,
            dataset="production",
            network="normal",
            sample_index=1,
            include_scenarios=True,
            template_database="template-production",
            working_database="working-production-normal-1",
            origin_url="https://localhost:63487",
            proxy_url="http://127.0.0.1:63488",
            ca_path=ca_path,
        )

    payload = harness.run_harness(
        kind="current",
        contract_path=contract,
        fixture_path=_fixture(tmp_path / "fixture.json"),
        entry_inventory_path=_inventory(tmp_path / "inventory.json"),
        runtime_root=ROOT,
        output_path=output,
        performance_run=performance_run,
    )

    assert payload["evidence_phase"] == expected_phase
    assert json.loads(output.read_text(encoding="utf-8"))["evidence_phase"] == expected_phase
    progress = [
        json.loads(line.removeprefix("PRODUCT_PROGRESS "))
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("PRODUCT_PROGRESS ")
        and '"operation_id":"view.project_budget.structure"' in line
    ]
    assert [(row["event"], row["stage"]) for row in progress] == [
        ("start", "scenario"),
        ("waiting", "scenario"),
        ("done", "scenario"),
    ]
    assert progress[-1]["status"] == "GREEN"
    assert scenario_lifecycle == [
        "prepare:view:project_budget:enter",
        "binding:view.project_budget.structure",
        "capture:view.project_budget.structure",
    ]
    assert not hasattr(probe, "_operation_progress_callback")


def test_performance_operation_loop_executes_six_representative_types(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
        "product_operation_performance",
    )
    operation_ids = [
        "view:contract_ledger:create",
        "view:project_info:edit",
        "view:project_info:delete",
        "view:project_info:restore",
        "import:off_process_cost:roundtrip",
        "view:flow:edit",
    ]
    contract = _write_json(
        tmp_path / "contract.json",
        {
            "schema": "costflow.product_behavior_parity.contract.v1",
            "required_views": ["flow"],
            "required_imports": ["source_ramp"],
            "runtime_scenarios": [],
        },
    )
    inventory = _write_json(
        tmp_path / "inventory.json",
        {
            "schema": "costflow.product_behavior_entry_inventory.v1",
            "binding": _git_binding(),
            "ready": True,
            "scan_errors": [],
            "operations": [
                {
                    "operation_id": operation_id,
                    "scenario_id": f"scenario-{index}",
                }
                for index, operation_id in enumerate(operation_ids)
            ],
        },
    )
    ca_path = tmp_path / "ca.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    invocation = harness.performance_invocation(
        run_index=1,
        dataset="production",
        network="normal",
        sample_index=1,
        include_scenarios=True,
        template_database="template-production",
        working_database="working-production-normal-1",
        origin_url="https://localhost:63487",
        proxy_url="http://127.0.0.1:63488",
        ca_path=ca_path,
    )
    executed = []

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
            return ["source_ramp"]

        @staticmethod
        def prepare_operation(operation):
            executed.append(("prepare", operation["operation_id"]))

        @staticmethod
        def operation_binding(operation):
            return {
                "control_id": f"focused.{operation['operation_id']}",
                "semantic_control_id": operation["operation_id"],
                "interaction": {"kind": "focused_ui"},
            }

        @staticmethod
        def execute_performance_operation(operation, binding, performance_run):
            operation_id = operation["operation_id"]
            executed.append(("ui", operation_id))
            measured = {
                "feedback_ms": 1.0,
                "stable_ms": 2.0,
                "server_query_job_ms": 3.0,
                "progress_shown": True,
                "progress_interval_ms": 100.0,
                "event_loop_p95_gap_ms": 1.0,
                "event_loop_max_gap_ms": 1.0,
                "http_request_count": 1,
                "http_bytes": 10,
            }
            measurement = harness.finalize_performance_measurement(
                operation_id,
                performance_run,
                measured,
                _complete_performance_observers(),
            )
            return {
                "control_id": binding["control_id"],
                "qt_observation": {"class_name": "QWidget"},
                "state": {"visible_record_ids": ["row-1"]},
                "measurement": measurement,
            }

        @staticmethod
        def close():
            return None

    monkeypatch.setattr(
        harness,
        "_build_current_probe",
        lambda _context, _app, **_kwargs: FakeProbe(),
    )

    payload = harness.run_harness(
        kind="current",
        contract_path=contract,
        fixture_path=_fixture(tmp_path / "fixture.json"),
        entry_inventory_path=inventory,
        runtime_root=ROOT,
        output_path=tmp_path / "performance.json",
        performance_run=invocation,
    )

    assert payload["ready"] is True
    assert [row["operation_id"] for row in payload["entry_operations"]] == operation_ids
    assert all(len(row["measurements"]) == 1 for row in payload["entry_operations"])
    assert [item for kind, item in executed if kind == "ui"] == [
        "view:contract_ledger:create",
        "import:off_process_cost:roundtrip",
    ]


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


def test_performance_invocation_is_one_dimension_and_scenarios_only_on_first_run(
    tmp_path: Path,
) -> None:
    ca_path = tmp_path / "ca.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    invocation = harness.performance_invocation(
        run_index=1,
        dataset="production",
        network="normal",
        sample_index=1,
        include_scenarios=True,
        template_database="template-production",
        working_database="working-production-normal-1",
        origin_url="https://localhost:63487",
        proxy_url="http://127.0.0.1:63488",
        ca_path=ca_path,
    )

    assert invocation == {
        "run_index": 1,
        "dataset": "production",
        "network": "normal",
        "sample_index": 1,
        "include_scenarios": True,
        "template_database": "template-production",
        "working_database": "working-production-normal-1",
        "origin_url": "https://localhost:63487",
        "proxy_url": "http://127.0.0.1:63488",
        "ca_path": str(ca_path.resolve()),
    }
    scenarios = [{"id": "view.flow.structure"}]
    assert harness.performance_scenarios(scenarios, invocation) == scenarios

    later = harness.performance_invocation(
        run_index=12,
        dataset="synthetic_2x",
        network="3mbps",
        sample_index=3,
        include_scenarios=False,
        template_database="template-synthetic-2x",
        working_database="working-synthetic-weak-3",
        origin_url="https://localhost:63487",
        proxy_url="http://127.0.0.1:63489",
        ca_path=ca_path,
    )
    assert harness.performance_scenarios(scenarios, later) == []

    with pytest.raises(harness.HarnessError, match="scenarios"):
        harness.performance_invocation(
            run_index=7,
            dataset="synthetic_2x",
            network="normal",
            sample_index=1,
            include_scenarios=True,
            template_database="template-synthetic-2x",
            working_database="working-synthetic-normal-1",
            origin_url="https://localhost:63487",
            proxy_url="http://127.0.0.1:63488",
            ca_path=ca_path,
        )


def test_transport_observer_reports_actual_request_delta_and_true_local_zero() -> None:
    observer = harness.HttpTransportObserver()
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                content=b"abc",
                headers={"Content-Length": "3"},
            )
        ),
        event_hooks={
            "request": [observer.on_request],
            "response": [observer.on_response],
        },
    )
    before = observer.snapshot()

    local_delta = observer.delta(before, observer.snapshot())
    assert local_delta == {"http_request_count": 0, "http_bytes": 0}

    client.get("https://example.test/runtime/snapshots/manifest")
    cloud_delta = observer.delta(before, observer.snapshot())
    assert cloud_delta == {"http_request_count": 1, "http_bytes": 3}
    client.close()


def test_business_permission_transport_bridge_reuses_injected_httpx_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from costflow.services import business_api_read_models, business_api_source_imports

    captured = {"business_transports": [], "raw_transports": []}

    def original_builder(_db, cloud, **kwargs):
        captured["cloud"] = cloud
        captured["business_transports"].append(kwargs.get("transport"))
        return "client"

    def original_raw_builder(_db, cloud, **kwargs):
        captured["cloud"] = cloud
        captured["raw_transports"].append(kwargs.get("transport"))
        return "raw-client"

    class FakeResponse:
        status_code = 200
        text = '{"ok":true}'
        content = b'{"ok":true}'
        headers = {"content-type": "application/json"}

    class FakeHttpClient:
        def __init__(self) -> None:
            self.calls = []

        def request(self, method, url, *, headers, content, timeout=None):
            self.calls.append((method, url, headers, content, timeout))
            return FakeResponse()

    monkeypatch.setattr(
        business_api_read_models,
        "build_business_api_client_from_cloud",
        original_builder,
    )
    monkeypatch.setattr(
        business_api_source_imports,
        "build_business_api_client_from_cloud",
        original_builder,
    )
    monkeypatch.setattr(
        business_api_source_imports,
        "build_raw_file_import_client_from_cloud",
        original_raw_builder,
    )
    restore = harness._install_business_api_transport_bridge()
    cloud = SimpleNamespace()
    http_client = FakeHttpClient()
    cloud._costflow_business_api_transport = harness._httpx_business_api_transport(http_client)
    try:
        assert business_api_read_models.build_business_api_client_from_cloud(object(), cloud) == (
            "client"
        )
        assert (
            business_api_source_imports.build_business_api_client_from_cloud(object(), cloud)
            == "client"
        )
        assert (
            business_api_source_imports.build_raw_file_import_client_from_cloud(object(), cloud)
            == "raw-client"
        )
        assert all(callable(item) for item in captured["business_transports"])
        assert captured["business_transports"][0](
            "GET",
            "https://localhost:63487/permissions/self",
            {"Accept": "application/json"},
            None,
        ) == (200, '{"ok":true}', {"content-type": "application/json"})
        assert callable(captured["raw_transports"][0])
        assert captured["raw_transports"][0](
            "POST",
            "https://localhost:63487/imports/raw",
            {"Content-Type": "application/octet-stream"},
            iter((b"abc",)),
            12.5,
        ) == (200, b'{"ok":true}')
        assert http_client.calls[0][1].startswith("https://localhost:63487/")
        assert http_client.calls[0][4] is None
        assert http_client.calls[1][4] == 12.5
    finally:
        restore()
    assert business_api_read_models.build_business_api_client_from_cloud is original_builder
    assert business_api_source_imports.build_business_api_client_from_cloud is original_builder
    assert (
        business_api_source_imports.build_raw_file_import_client_from_cloud is original_raw_builder
    )


def test_operation_load_kind_uses_explicit_product_semantics() -> None:
    assert harness.operation_load_kind("import:source_ramp:roundtrip") == "long_task"
    assert harness.operation_load_kind("view:flow:enter") == "cold"
    assert harness.operation_load_kind("view:flow:refresh") == "cold"
    assert harness.operation_load_kind("view:flow:edit") == "mutation"
    assert harness.operation_load_kind("view:flow:sort") == "hot"
    assert (
        harness.operation_load_kind(
            "view:flow:export",
            observed_background_task=True,
            observed_cloud_write=False,
        )
        == "long_task"
    )
    assert (
        harness.operation_load_kind(
            "inventory:static:qaction:example",
            observed_background_task=False,
            observed_cloud_write=True,
        )
        == "mutation"
    )
    with pytest.raises(harness.HarnessError, match="observer"):
        harness.operation_load_kind("view:flow:export")


def test_authoritative_runtime_operations_classify_into_exact_shared_families() -> None:
    operations = [
        {"operation_id": "view:flow:enter", "source": "contract_view_operation"},
        {"operation_id": "view:flow:search", "source": "contract_view_operation"},
        {"operation_id": "view:flow:filter", "source": "contract_view_operation"},
        {"operation_id": "view:flow:sort", "source": "contract_view_operation"},
        {"operation_id": "view:flow:export", "source": "contract_view_operation"},
        {
            "operation_id": "view:contract_ledger:create",
            "source": "contract_view_operation",
        },
        {
            "operation_id": "import:off_process_cost:roundtrip",
            "source": "contract_import_operation",
        },
        {
            "operation_id": "inventory:static:button:smoke",
            "source": "static_inventory",
            "inventory_id": "static:button:smoke",
            "static_category": "button",
            "static_attributes": {
                "owner": "MainWindow",
                "action_id": "smoke.button",
                "object_name": "",
                "translation_key": "",
            },
        },
        {
            "operation_id": "inventory:static:button:translated",
            "source": "static_inventory",
            "inventory_id": "static:button:translated",
            "static_category": "button",
            "static_attributes": {
                "owner": "AnalysisMixin._v2_open_scoped_profile_picker",
                "action_id": "",
                "object_name": "",
                "translation_key": "common.cancel",
            },
        },
    ]

    specs = [harness._operation_family_spec(operation) for operation in operations]

    mappings = harness.performance_operation_mappings(operations)
    focused_import_mapping = harness.performance_operation_mappings([operations[6]])
    assert set(focused_import_mapping) == {"import:off_process_cost:roundtrip"}
    assert (
        focused_import_mapping["import:off_process_cost:roundtrip"][
            "measurement_source_operation_id"
        ]
        == "import:off_process_cost:roundtrip"
    )
    assert set(mappings) == {operation["operation_id"] for operation in operations}
    assert {row["resource_path"] for row in mappings.values()} == {
        "view.authoritative_projection_load",
        "view.local_qt_search_transform",
        "view.local_qt_filter_transform",
        "view.local_qt_sort_transform",
        "view.local_current_page_csv_export",
        "business_api.mutation_projection",
        "business_api.import_job_projection",
        "phase5_behavior_only/not_performance_applicable",
    }
    assert {
        row["measurement_source_operation_id"]
        for row in mappings.values()
        if row["measurement_source_operation_id"] is not None
    } == {
        "view:flow:enter",
        "view:flow:search",
        "view:flow:filter",
        "view:flow:sort",
        "view:flow:export",
        "view:contract_ledger:create",
        "import:off_process_cost:roundtrip",
    }
    assert all(
        row["equivalence_basis"]["schema"] == "costflow.performance_resource_equivalence.v1"
        and row["equivalence_basis"]["resource_path"] == row["resource_path"]
        and row["equivalence_basis"]["representative_id"] == row["measurement_source_operation_id"]
        and len(row["equivalence_basis_sha256"]) == 64
        and all(character in "0123456789abcdef" for character in row["equivalence_basis_sha256"])
        for row in mappings.values()
    )
    assert all(
        spec.resource_path and spec.load_kind and spec.binding_strategy and spec.interaction_kind
        for spec in specs
    )
    assert {spec.resource_path for spec in specs if spec.family.startswith("static.")} == {
        "phase5_behavior_only/not_performance_applicable"
    }
    assert specs[-1].family == "static.stable_button_translation_key"
    with pytest.raises(FrozenInstanceError):
        specs[0].family = "changed"


def test_performance_crud_routes_cover_exact_direct_and_derived_operations() -> None:
    routes = harness.performance_crud_routes()

    assert len(routes) == 28
    assert sum(row["kind"] == "direct_crud" for row in routes.values()) == 20
    assert sum(row["kind"] == "derived_edit" for row in routes.values()) == 8
    assert routes["view:contract_ledger:create"]["entity_type"] == "contract_ledger"
    assert routes["view:cost_code_dict:restore"]["entity_type"] == "cost_code_dict"
    assert routes["view:off_process_cost:delete"]["entity_type"] == "off_process_cost"
    assert routes["view:project_info:edit"]["entity_type"] == "project_master"
    assert routes["view:supplier:create"]["entity_type"] == "vendor_master"
    assert "view:worker_roster:restore" not in routes
    assert routes["view:flow:edit"] == {
        "kind": "derived_edit",
        "view": "flow",
        "action": "edit",
    }


@pytest.mark.parametrize("interaction_kind", ["inspect", "modal_cancel_click"])
def test_performance_operation_truth_rejects_noop_crud_and_import_bindings(
    interaction_kind: str,
) -> None:
    for operation_id in (
        "view:project_info:create",
        "view:flow:edit",
        "import:source_ramp:roundtrip",
    ):
        with pytest.raises(harness.HarnessError, match="truthful"):
            harness.validate_performance_operation_binding(
                operation_id,
                {"interaction": {"kind": interaction_kind}},
            )

    harness.validate_performance_operation_binding(
        "view:flow:filter",
        {"interaction": {"kind": "modal_cancel_click"}},
    )


def test_derived_edit_requires_one_registry_and_qt_editable_field() -> None:
    row = {
        "values": {"amount": "10.00", "description": "Original"},
        "editable_fields": ["amount", "description"],
        "field_revisions": {"amount": "4", "description": "7"},
        "field_mutations": {
            "amount": {
                "operation": "upsert",
                "entity_type": "off_process_cost",
                "entity_id": "row-1",
                "field_key": "amount",
                "payload": {"row_id": "row-1", "field_key": "amount"},
            },
            "description": {
                "operation": "upsert",
                "entity_type": "off_process_cost",
                "entity_id": "row-1",
                "field_key": "description",
                "payload": {"row_id": "row-1", "field_key": "description"},
            },
        },
    }

    resolved = harness.resolve_unique_derived_edit(
        row,
        qt_editable_fields={"amount"},
        legal_fixture_values={"amount": "11.00"},
    )

    assert resolved == {
        "field_key": "amount",
        "original_value": "10.00",
        "new_value": "11.00",
        "expected_revision": "4",
        "mutation": row["field_mutations"]["amount"],
    }
    with pytest.raises(harness.HarnessError, match="exactly one"):
        harness.resolve_unique_derived_edit(
            row,
            qt_editable_fields={"amount", "description"},
            legal_fixture_values={"amount": "11.00", "description": "Changed"},
        )
    with pytest.raises(harness.HarnessError, match="legal fixture"):
        harness.resolve_unique_derived_edit(
            row,
            qt_editable_fields={"amount"},
            legal_fixture_values={},
        )


def _direct_crud_candidates() -> list[dict]:
    return [
        {
            "entity_type": "project_master",
            "operation": operation,
            "request": {
                "operation": operation,
                "entity_type": "project_master",
                "entity_id": "authority-project",
                "field_key": ("project_info_project_name" if operation == "upsert" else None),
                "expected_revision": 0 if operation == "upsert" else 1,
                "payload": (
                    {
                        "field_key": "project_info_project_name",
                        "new_value": "Authority Project",
                        "project_number": "AUTH-001",
                    }
                    if operation == "upsert"
                    else {}
                ),
                "idempotency_key": f"fixture-{operation}",
                "client_mutation_id": f"fixture-{operation}",
            },
        }
        for operation in ("upsert", "delete", "restore")
    ]


def test_direct_crud_plan_binds_candidate_to_runtime_authority() -> None:
    plan = harness.build_direct_crud_plan(
        "view:project_info:create",
        _direct_crud_candidates(),
        unique_entity_id="performance-project-001",
        project_id="runtime-project-001",
    )

    assert plan["entity_type"] == "project_master"
    assert plan["source_entity_id"] == "authority-project"
    assert plan["entity_id"] == "performance-project-001"
    assert plan["commands"]["upsert"]["entity_id"] == "performance-project-001"
    assert plan["commands"]["upsert"]["payload"] == {
        "field_key": "project_info_project_name",
        "new_value": "Authority Project",
        "project_number": "AUTH-001",
        "project_id": "runtime-project-001",
    }
    assert {command["payload"]["project_id"] for command in plan["commands"].values()} == {
        "runtime-project-001"
    }
    assert "expected_revision" not in plan["commands"]["upsert"]
    assert "idempotency_key" not in plan["commands"]["upsert"]
    assert "client_mutation_id" not in plan["commands"]["upsert"]
    matching_sse = {
        "entity_id": "performance-project-001",
        "client_mutation_id": "runtime-client-001",
        "event_sequence": 17,
        "operation": "upsert",
    }
    assert (
        harness._correlated_mutation_sse(
            [
                {
                    "entity_id": "",
                    "client_mutation_id": "runtime-client-001",
                    "event_sequence": 17,
                    "operation": "upsert",
                },
                {
                    "entity_id": "performance-project-001",
                    "client_mutation_id": "unrelated-client",
                    "event_sequence": 16,
                    "operation": "upsert",
                },
                matching_sse,
            ],
            {
                "client_mutation_id": "runtime-client-001",
                "event_sequence": 17,
            },
            entity_id="performance-project-001",
        )
        == matching_sse
    )


def test_direct_crud_identity_derivation_preserves_each_entity_grammar() -> None:
    operation_id = "view:off_process_cost:create"
    run_identity = hashlib.sha256(b"formal-root/run-01/raw.json").hexdigest()
    name = f"{run_identity}/production/3mbps/2/view:off_process_cost:create"
    source_uuid = "22222222-2222-5222-8222-222222222222"
    assert harness.derive_direct_crud_entity_id(
        source_uuid,
        operation_id=operation_id,
        dataset="production",
        network="3mbps",
        sample_index=2,
        run_identity=run_identity,
        existing_ids=set(),
    ) == str(uuid.uuid5(uuid.UUID(source_uuid), name))

    cost_code = harness.derive_direct_crud_entity_id(
        "01-00-0010",
        operation_id="view:cost_code_dict:create",
        dataset="synthetic_2x",
        network="normal",
        sample_index=3,
        run_identity=run_identity,
        existing_ids=set(),
    )
    assert [len(part) for part in cost_code.split("-")] == [2, 2, 4]
    assert cost_code.split("-")[:2] == ["01", "00"]
    assert cost_code.split("-")[2].isdigit()

    free_text = harness.derive_direct_crud_entity_id(
        "authority-project",
        operation_id="view:project_info:create",
        dataset="production",
        network="normal",
        sample_index=1,
        run_identity=run_identity,
        existing_ids=set(),
        max_length=24,
    )
    assert free_text.startswith("authority-")
    assert len(free_text) == 24
    with pytest.raises(harness.HarnessError, match="collision"):
        harness.derive_direct_crud_entity_id(
            "authority-project",
            operation_id="view:project_info:create",
            dataset="production",
            network="normal",
            sample_index=1,
            run_identity=run_identity,
            existing_ids={free_text},
            max_length=24,
        )

    retry = harness.derive_direct_crud_entity_id(
        "authority-project",
        operation_id="view:project_info:create",
        dataset="production",
        network="normal",
        sample_index=1,
        run_identity=run_identity,
        existing_ids=set(),
        max_length=24,
    )
    next_run = harness.derive_direct_crud_entity_id(
        "authority-project",
        operation_id="view:project_info:create",
        dataset="production",
        network="normal",
        sample_index=1,
        run_identity=hashlib.sha256(b"formal-root/run-02/raw.json").hexdigest(),
        existing_ids=set(),
        max_length=24,
    )
    assert retry == free_text
    assert next_run != free_text


@pytest.mark.gate_b
@pytest.mark.real_qt_input_dialog
def test_contract_create_ui_entry_uses_uuid_and_dialog_product_paths(qapp) -> None:
    uuid_button = QPushButton("Add contract")
    uuid_submissions = []

    def uuid_clicked() -> None:
        from PyQt6.QtWidgets import QInputDialog

        contract_name, accepted = QInputDialog.getText(None, "Add contract", "Contract name:")
        uuid_submissions.append(
            {
                "entity_id": uuid.uuid4().hex,
                "accepted": accepted,
                "payload": {"contract_name": contract_name},
            }
        )

    uuid_button.clicked.connect(uuid_clicked)
    uuid_window = SimpleNamespace(
        _v2_top_toolbar=SimpleNamespace(btn_master_add_row=uuid_button),
        _v2_cloud_last_mutation_error="",
    )
    uuid_receipt = harness.execute_direct_create_ui_entry(
        uuid_window,
        strategy="uuid",
        entity_id="contract-performance-001",
        dialog_answers=("Plan-owned Authority Contract",),
        await_complete=lambda: "confirmed",
    )
    assert uuid_submissions == [
        {
            "entity_id": "contract-performance-001",
            "accepted": True,
            "payload": {"contract_name": "Plan-owned Authority Contract"},
        }
    ]
    assert uuid_receipt["strategy"] == "uuid"
    assert uuid_receipt["dialog_answer_count"] == 1


@pytest.mark.real_qt_input_dialog
def test_contract_create_answers_dialog_with_early_widget_wrapper(qapp) -> None:
    from PyQt6.QtWidgets import QInputDialog, QWidget

    wrappers = []

    class Parent(QWidget):
        def childEvent(self, event):
            if event.added():
                wrappers.append(event.child())
            super().childEvent(event)

    window = Parent()
    button = QPushButton(window)
    window._v2_top_toolbar = SimpleNamespace(btn_master_add_row=button)
    answers = []
    button.clicked.connect(lambda: answers.append(QInputDialog.getText(window, "Contract", "Name")))

    def close_unanswered_dialog():
        dialog = qapp.activeModalWidget()
        if dialog is not None and dialog.inherits("QInputDialog") and dialog.parentWidget() is window:
            dialog.close()

    timeout = QTimer(window)
    timeout.setSingleShot(True)
    timeout.timeout.connect(close_unanswered_dialog)
    timeout.start(3000)
    try:
        receipt = harness.execute_direct_create_ui_entry(
            window, strategy="uuid", entity_id="example", dialog_answers=("Example contract",),
            await_complete=lambda: None,
        )
    finally:
        timeout.stop()
        window.close()
    assert receipt["dialog_answer_count"] == 1
    assert answers == [("Example contract", True)]


def test_measure_operation_separates_first_stable_from_complete_and_uses_real_deltas(
    real_main_window,
) -> None:
    app = QApplication.instance()
    assert app is not None
    observer = harness.HttpTransportObserver()
    progress_events = []

    result = harness.measure_operation(
        app=app,
        transport_observer=observer,
        start_action=lambda: "clicked",
        await_first_stable=lambda: progress_events.append(1.0) or "pending",
        await_complete=lambda: progress_events.append(1.2) or "confirmed",
        progress_event_times=progress_events,
    )

    assert result["action_result"] == "clicked"
    assert result["stable_result"] == "pending"
    assert result["complete_result"] == "confirmed"
    assert 0 <= result["feedback_ms"] <= result["stable_ms"]
    assert result["stable_ms"] <= result["server_query_job_ms"]
    assert result["progress_shown"] is True
    assert result["progress_interval_ms"] == pytest.approx(200)
    assert result["http_request_count"] == 0
    assert result["http_bytes"] == 0
    assert result["event_loop_p95_gap_ms"] >= 0
    assert result["event_loop_max_gap_ms"] >= 0


def _complete_performance_observers() -> dict:
    return {
        "affected_records": 1,
        "affected_projections": 1,
        "repaint_count": 1,
        "local_business_writes": 0,
        "second_client_visible_ms": 1.0,
        "incremental_projection_p95_ms": 1.0,
        "incremental_projection_max_ms": 1.0,
        "triggered_full_table_read": False,
        "triggered_full_rebuild": False,
        "sync_engine": False,
        "sync_queue": False,
        "polling": False,
        "ui_thread_io": False,
        "atomic_snapshot": True,
        "generation_id": "generation-1",
        "cancellation_token": "token-1",
        "revision_before": "revision-1",
        "revision_after": "revision-2",
        "content_hash_before": "a" * 64,
        "content_hash_after": "b" * 64,
        "cloud_path": {field: True for field in harness.PERFORMANCE_CLOUD_PATH_FIELDS},
    }


@pytest.mark.parametrize(
    "operation_id",
    [
        "view:project_info:create",
        "view:project_info:edit",
        "view:project_info:delete",
        "view:project_info:restore",
        "import:source_ramp:roundtrip",
        "view:flow:edit",
    ],
)
def test_representative_performance_lifecycles_require_complete_observers(
    operation_id: str,
    real_main_window,
    tmp_path: Path,
) -> None:
    app = QApplication.instance()
    assert app is not None
    ca_path = tmp_path / f"{operation_id.replace(':', '-')}.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    invocation = harness.performance_invocation(
        run_index=1,
        dataset="production",
        network="normal",
        sample_index=1,
        include_scenarios=True,
        template_database="template-production",
        working_database="working-production-normal-1",
        origin_url="https://localhost:63487",
        proxy_url="http://127.0.0.1:63488",
        ca_path=ca_path,
    )
    events = []
    result = harness.execute_measured_performance_lifecycle(
        operation_id=operation_id,
        invocation=invocation,
        app=app,
        transport_observer=harness.HttpTransportObserver(),
        prepare=lambda: events.append("prepare") or {"revision": "revision-1"},
        ui_action=lambda: events.append("ui") or "started",
        await_first_stable=lambda: events.append("stable") or "pending",
        await_complete=lambda: events.append("complete") or "confirmed",
        capture_state=lambda: {"visible_record_ids": ["row-1"]},
        observer_snapshot=_complete_performance_observers,
        cleanup=lambda: events.append("cleanup") or {"revision": "revision-3"},
        progress_event_times=[1.0, 1.2],
    )

    assert events == ["prepare", "ui", "stable", "complete", "cleanup"]
    assert result["measurement"]["operation_id"] == operation_id
    assert result["measurement"]["dataset"] == "production"
    assert result["measurement"]["network"] == "normal"
    assert result["measurement"]["sample_index"] == 1
    assert result["measurement"]["cloud_path"] == {
        field: True for field in harness.PERFORMANCE_CLOUD_PATH_FIELDS
    }


def test_performance_lifecycle_rejects_one_missing_observer(
    real_main_window,
    tmp_path: Path,
) -> None:
    app = QApplication.instance()
    assert app is not None
    observers = _complete_performance_observers()
    observers.pop("repaint_count")
    ca_path = tmp_path / "ca.pem"
    ca_path.write_text("test-ca", encoding="utf-8")
    invocation = harness.performance_invocation(
        run_index=1,
        dataset="production",
        network="normal",
        sample_index=1,
        include_scenarios=True,
        template_database="template-production",
        working_database="working-production-normal-1",
        origin_url="https://localhost:63487",
        proxy_url="http://127.0.0.1:63488",
        ca_path=ca_path,
    )
    cleaned = []

    with pytest.raises(harness.HarnessError, match="repaint_count"):
        harness.execute_measured_performance_lifecycle(
            operation_id="view:flow:edit",
            invocation=invocation,
            app=app,
            transport_observer=harness.HttpTransportObserver(),
            prepare=lambda: None,
            ui_action=lambda: None,
            await_first_stable=lambda: None,
            await_complete=lambda: None,
            capture_state=lambda: {},
            observer_snapshot=lambda: observers,
            cleanup=lambda: cleaned.append(True),
            progress_event_times=[],
        )
    assert cleaned == [True]


def test_incomplete_cloud_path_error_preserves_actual_transport_diagnostics() -> None:
    observers = _complete_performance_observers()
    observers["cloud_path"]["sse"] = False
    measured = {
        "feedback_ms": 1.0,
        "stable_ms": 2.0,
        "server_query_job_ms": 3.0,
        "progress_shown": False,
        "progress_interval_ms": 0.0,
        "event_loop_p95_gap_ms": 1.0,
        "event_loop_max_gap_ms": 1.0,
        "http_request_count": 4,
        "http_bytes": 128,
    }

    with pytest.raises(harness.HarnessError) as caught:
        harness.finalize_performance_measurement(
            "view:flow:enter",
            {
                "dataset": "production",
                "network": "normal",
                "sample_index": 1,
            },
            measured,
            observers,
        )

    error = str(caught.value)
    assert '"sse": false' in error
    assert '"http_request_count": 4' in error
    assert '"http_bytes": 128' in error


def test_real_probe_flow_enter_performance_uses_unique_real_view_button(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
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
    clicked = []
    listener_skip_at_click = []
    real_main_window._v2_skip_cloud_change_listener_once = True
    real_main_window._v2_home_view_buttons["flow"].clicked.connect(
        lambda: (
            clicked.append("flow"),
            listener_skip_at_click.append(real_main_window._v2_skip_cloud_change_listener_once),
        )
    )
    captured = {}

    def focused_lifecycle(**kwargs):
        captured.update(kwargs)
        control_id, qt_observation = kwargs["ui_action"]()
        return {
            "state": {"visible_record_ids": ["row-1"]},
            "measurement": {"operation_id": "view:flow:enter"},
            "action_result": (control_id, qt_observation),
        }

    monkeypatch.setattr(
        harness,
        "execute_measured_performance_lifecycle",
        focused_lifecycle,
    )
    probe.performance_invocation = {"dataset": "production"}
    probe.transport_observer = harness.HttpTransportObserver()
    probe._execute_flow_enter_observer_snapshot = lambda: _complete_performance_observers()

    operation = {"operation_id": "view:flow:enter"}
    binding = probe.operation_binding(operation)
    result = probe.execute_performance_operation(
        operation,
        binding,
        probe.performance_invocation,
    )

    assert clicked == ["flow"]
    assert listener_skip_at_click == [False]
    assert captured["operation_id"] == "view:flow:enter"
    assert result["control_id"] == "home.view.flow"
    assert (
        result["qt_observation"]["class_name"]
        == type(real_main_window._v2_home_view_buttons["flow"]).__name__
    )


def test_resource_sources_dispatch_to_shared_performance_adapters(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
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
    rows = [
        GridRow(
            row_id="dispatch-beta",
            record_id=2,
            level=0,
            cells={"request_no": "Beta request", "payee": "Vendor B"},
            raw_cells={"request_no": "Beta request", "payee": "Vendor B"},
        ),
        GridRow(
            row_id="dispatch-alpha",
            record_id=1,
            level=0,
            cells={"request_no": "Alpha request", "payee": "Vendor A"},
            raw_cells={"request_no": "Alpha request", "payee": "Vendor A"},
        ),
    ]
    real_main_window._v2_dyn_grid.apply_authoritative_rows(
        rows=rows,
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    real_main_window._v2_base_grid_rows = list(rows)
    real_main_window._v2_grid_header_filters = {}
    real_main_window._v2_grid_header_sorts = {}
    calls = []

    def shared_adapter(operation, binding, invocation, spec):
        calls.append(
            (
                operation["operation_id"],
                binding["semantic_control_id"],
                dict(invocation),
                spec.family,
            )
        )
        return {"family": spec.family}

    monkeypatch.setattr(
        probe,
        "_execute_non_mutation_view_performance_operation",
        shared_adapter,
        raising=False,
    )
    monkeypatch.setattr(
        probe,
        "_execute_import_performance_operation",
        shared_adapter,
        raising=False,
    )
    operations = [
        {
            "source": "contract_view_operation",
            "operation_id": "view:flow:enter",
        },
        {
            "source": "contract_view_operation",
            "operation_id": "view:flow:search",
        },
        {
            "source": "contract_view_operation",
            "operation_id": "view:flow:filter",
        },
        {
            "source": "contract_view_operation",
            "operation_id": "view:flow:sort",
        },
        {
            "source": "contract_view_operation",
            "operation_id": "view:flow:export",
        },
        {
            "source": "contract_import_operation",
            "operation_id": "import:off_process_cost:roundtrip",
        },
    ]
    invocation = {"dataset": "production", "network": "normal", "sample_index": 1}

    results = [
        probe.execute_performance_operation(
            operation,
            probe.operation_binding(operation),
            invocation,
        )
        for operation in operations
    ]

    assert [row[3] for row in calls] == [
        "view.cold_enter_refresh",
        "view.hot_search",
        "view.hot_filter",
        "view.hot_sort",
        "view.export_observed",
        "import.business_direct",
    ]
    assert [result["family"] for result in results] == [row[3] for row in calls]
    assert all(row[0] == row[1] for row in calls)
    assert all(row[2] == invocation for row in calls)


def test_contract_create_performance_dispatch_uses_truthful_real_toolbar_entry(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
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
    operation = {
        "operation_id": "view:contract_ledger:create",
        "source": "contract_view_operation",
    }
    binding = probe.operation_binding(operation)
    captured = {}

    def execute(operation, binding, invocation):
        captured.update(
            operation=dict(operation),
            binding=dict(binding),
            invocation=dict(invocation),
        )
        return {"dispatched": True}

    monkeypatch.setattr(
        probe,
        "_execute_direct_crud_performance_operation",
        execute,
        raising=False,
    )

    result = probe.execute_performance_operation(
        operation,
        binding,
        {"dataset": "production", "network": "normal", "sample_index": 1},
    )

    assert binding["target"] is real_main_window._v2_top_toolbar.btn_master_add_row
    assert binding["interaction"] == {"kind": "performance_direct_crud"}
    assert captured["operation"] == operation
    assert captured["binding"]["semantic_control_id"] == operation["operation_id"]
    assert result == {"dispatched": True}


@pytest.mark.gate_b
@pytest.mark.real_qt_input_dialog
def test_contract_create_performance_executes_real_ui_readback_and_cleanup(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from costflow.services.scoped_views import Scope
    from scripts import phase9_full_cloud_authority_ui_driver as authority

    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID", "project-a")

    app = QApplication.instance()
    assert app is not None
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    lifecycle = []
    cleanup_commands = []

    class FakeSignal:
        def __init__(self) -> None:
            self._slots = []

        def connect(self, slot) -> None:
            self._slots.append(slot)

        def disconnect(self, slot) -> None:
            self._slots.remove(slot)

        def emit(self, *args) -> None:
            for slot in list(self._slots):
                slot(*args)

    class Runtime:
        def submit_mutation(self, command):
            cleanup_commands.append(command)
            real_main_window._v2_cloud_row_metadata = {}
            return SimpleNamespace(revision="2")

    class Observer:
        def __init__(self, _desktop) -> None:
            lifecycle.append("observer_init")

        def begin(self) -> None:
            lifecycle.append("observer_begin")

        def close(self) -> None:
            lifecycle.append("observer_close")

        def receipt(self):
            return {"paint_count": 1}

    class SecondWorker:
        def __init__(self) -> None:
            self.changed = FakeSignal()

        def isRunning(self) -> bool:
            return True

    class SecondDesktop:
        def __init__(self) -> None:
            self.window = SimpleNamespace(
                _v2_cloud_row_metadata={},
                _nav_apply_scoped=lambda *_args: None,
                _v2_cloud_change_worker=SecondWorker(),
            )

        def load_view(self, view: str, **_kwargs) -> None:
            lifecycle.append(f"second_readback:{view}")
            self.window._v2_cloud_row_metadata = dict(real_main_window._v2_cloud_row_metadata)

    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        runtime=Runtime(),
        desktop=SimpleNamespace(app=app),
        second_desktop=SecondDesktop(),
    )
    probe.transport_observer = harness.HttpTransportObserver()
    probe.performance_invocation = {
        "dataset": "production",
        "network": "normal",
        "sample_index": 1,
        "_raw_output_path_sha256": "b" * 64,
    }
    probe._execute_flow_enter_observer_snapshot = lambda: _complete_performance_observers()
    real_main_window._v2_view_mode = ViewMode.CONTRACT_LEDGER
    real_main_window._nav_scope = Scope("project_id", "project-a")
    real_main_window._v2_cloud_row_metadata = {}
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        revision="contract_ledger:1",
        content_hash="a" * 64,
    )
    real_main_window._costflow_db = SimpleNamespace(close=lambda: None)
    real_main_window._v2_cloud_runtime = object()
    real_main_window._v2_cloud_active_mutation = None
    real_main_window._v2_cloud_mutation_worker = None
    real_main_window._v2_cloud_mutation_queue = []
    real_main_window._v2_cloud_last_mutation_error = ""
    real_main_window._v2_top_toolbar.btn_master_add_row.setEnabled(True)
    monkeypatch.setattr(authority, "Phase3ProjectionObserver", Observer)
    monkeypatch.setattr(
        probe,
        "_await_current_permission_snapshot",
        lambda: lifecycle.append("permission_ready"),
    )
    def publish_authoritative_snapshot(*_args, **_kwargs) -> None:
        real_main_window._v2_cloud_snapshot = SimpleNamespace(
            revision="contract_ledger:1",
            content_hash="a" * 64,
        )

    monkeypatch.setattr(probe, "_await_authoritative_view", publish_authoritative_snapshot)
    monkeypatch.setattr(
        real_main_window,
        "_v2_request_authoritative_view",
        lambda *_args, **_kwargs: True,
    )

    monkeypatch.setattr(
        real_main_window,
        "_v2_guard_edit",
        lambda *_args, **_kwargs: lifecycle.append("_v2_guard_edit") or True,
    )

    class RunningWorker:
        def __init__(self) -> None:
            self.completed = FakeSignal()

        def isRunning(self) -> bool:
            return True

    def submit_action(**kwargs) -> bool:
        lifecycle.append("_v2_submit_authoritative_action")
        entity_id = str(kwargs["entity_id"])
        worker = RunningWorker()
        client_mutation_id = "c" * 32
        real_main_window._v2_cloud_active_mutation = {
            "entity_id": entity_id,
            "command": SimpleNamespace(client_mutation_id=client_mutation_id),
        }
        real_main_window._v2_cloud_mutation_worker = worker

        def complete() -> None:
            metadata = {
                entity_id: {
                    "entity_type": "contract_ledger",
                    "entity_id": entity_id,
                    "row_revision": "1",
                }
            }
            real_main_window._v2_cloud_row_metadata = metadata
            probe._second_desktop.window._v2_cloud_row_metadata = dict(metadata)
            result = SimpleNamespace(event_sequence=1, revision="1")
            worker.completed.emit(None, result)
            probe._second_desktop.window._v2_cloud_change_worker.changed.emit(
                None,
                None,
                SimpleNamespace(
                    entity_id=entity_id,
                    client_mutation_id=client_mutation_id,
                    sequence=1,
                    operation="upsert",
                ),
            )
            real_main_window._v2_cloud_active_mutation = None
            real_main_window._v2_cloud_mutation_worker = None

        QTimer.singleShot(0, complete)
        return True

    monkeypatch.setattr(
        real_main_window,
        "_v2_submit_authoritative_action",
        submit_action,
    )
    operation = {
        "operation_id": "view:contract_ledger:create",
        "source": "contract_view_operation",
    }
    binding = probe.operation_binding(operation)

    result = probe.execute_performance_operation(
        operation,
        binding,
        probe.performance_invocation,
    )

    assert lifecycle[:6] == [
        "observer_init",
        "permission_ready",
        "second_readback:contract_ledger",
        "observer_begin",
        "_v2_guard_edit",
        "_v2_submit_authoritative_action",
    ]
    assert "second_readback:contract_ledger" in lifecycle
    assert lifecycle[-1] == "observer_close"
    assert result["state"]["action_source"] == ("_v2_master_add_row/_v2_ledger_add_contract")
    assert result["state"]["created_readback"]["row_revision"] == "1"
    assert result["state"]["ui_trace"] == {
        "guard_called": True,
        "guard_decision": True,
        "submit_called": True,
        "submit_return": True,
    }
    assert result["state"]["cleanup"]["zero_residual"] is True
    assert real_main_window._v2_cloud_row_metadata == {}
    assert len(cleanup_commands) == 1
    assert cleanup_commands[0].operation == "delete"


def test_contract_create_waits_for_permission_refresh_publication_before_click(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import phase9_full_cloud_authority_ui_driver as authority

    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID", "project-a")

    app = QApplication.instance()
    assert app is not None
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    events: list[str] = []

    class Observer:
        def __init__(self, _desktop) -> None:
            pass

        def begin(self) -> None:
            events.append("observer_begin")

        def close(self) -> None:
            pass

    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        runtime=object(),
        desktop=SimpleNamespace(app=app),
        second_desktop=SimpleNamespace(
            window=real_main_window,
            load_view=lambda *_args, **_kwargs: real_main_window._v2_cloud_snapshot,
        ),
    )
    probe.transport_observer = harness.HttpTransportObserver()
    probe.performance_invocation = {
        "dataset": "production",
        "network": "normal",
        "sample_index": 1,
        "_raw_output_path_sha256": "b" * 64,
    }
    real_main_window._v2_view_mode = ViewMode.CONTRACT_LEDGER
    real_main_window._v2_cloud_row_metadata = {}
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        revision="contract_ledger:1",
        content_hash="a" * 64,
    )
    real_main_window._v2_cloud_runtime = object()
    real_main_window._v2_cloud_fail_closed_reason = ""
    real_main_window._v2_cloud_active_mutation = None
    real_main_window._v2_cloud_mutation_worker = None
    real_main_window._v2_cloud_mutation_queue = []
    real_main_window._v2_cloud_last_mutation_error = ""
    real_main_window._v2_top_toolbar.btn_master_add_row.setEnabled(True)
    monkeypatch.setattr(authority, "Phase3ProjectionObserver", Observer)

    def await_permission() -> None:
        events.append("permission_callback_refresh")
        real_main_window._v2_cloud_snapshot = None

    def await_publication(view: str, *, enable_change_listener: bool = False) -> None:
        assert view == "contract_ledger"
        assert enable_change_listener is True
        assert real_main_window._v2_cloud_snapshot is None
        events.append("second_authoritative_await")
        real_main_window._v2_cloud_snapshot = SimpleNamespace(
            revision="contract_ledger:2",
            content_hash="b" * 64,
        )

    monkeypatch.setattr(probe, "_await_current_permission_snapshot", await_permission)
    monkeypatch.setattr(probe, "_await_authoritative_view", await_publication)
    monkeypatch.setattr(
        real_main_window,
        "_v2_guard_edit",
        lambda *_args, **_kwargs: True,
    )

    class RunningWorker:
        changed = SimpleNamespace(connect=lambda *_args: None)
        completed = SimpleNamespace(connect=lambda *_args: None)

        def isRunning(self) -> bool:
            return True

    real_main_window._v2_cloud_change_worker = RunningWorker()

    def submit_action(**_kwargs) -> bool:
        real_main_window._v2_cloud_active_mutation = {
            "operation": "upsert",
            "command": SimpleNamespace(client_mutation_id="mutation-1"),
        }
        real_main_window._v2_cloud_mutation_worker = RunningWorker()
        return True

    monkeypatch.setattr(
        real_main_window,
        "_v2_submit_authoritative_action",
        submit_action,
    )

    def click_entry(window, **kwargs):
        events.append("click")
        assert window._v2_guard_edit("新增行") is True
        assert window._v2_submit_authoritative_action(
            operation="upsert",
            entity_type="contract_ledger",
            entity_id=str(kwargs["entity_id"]),
            payload={},
            create=True,
        )
        return {"control_id": "toolbar.create", "dialog_answer_count": 1}

    monkeypatch.setattr(harness, "execute_direct_create_ui_entry", click_entry)

    class SequenceComplete(Exception):
        pass

    def lifecycle(**kwargs):
        kwargs["prepare"]()
        kwargs["ui_action"]()
        raise SequenceComplete

    monkeypatch.setattr(harness, "execute_measured_performance_lifecycle", lifecycle)
    operation = {
        "operation_id": "view:contract_ledger:create",
        "source": "contract_view_operation",
    }
    binding = probe.operation_binding(operation)

    with pytest.raises(SequenceComplete):
        probe.execute_performance_operation(
            operation,
            binding,
            probe.performance_invocation,
        )

    assert events == [
        "permission_callback_refresh",
        "second_authoritative_await",
        "observer_begin",
        "click",
    ]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("guard", "contract create edit guard returned false"),
        ("submit", "contract create authoritative submit returned false"),
        ("async", "original async mutation failure"),
    ],
)
@pytest.mark.gate_b
@pytest.mark.real_qt_input_dialog
def test_contract_create_performance_preserves_ui_mutation_failure(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    message: str,
) -> None:
    from costflow.services.scoped_views import Scope
    from scripts import phase9_full_cloud_authority_ui_driver as authority

    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID", "project-a")

    app = QApplication.instance()
    assert app is not None
    context = harness.HarnessContext(
        kind="current",
        phase="product_operation_performance",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )

    class Runtime:
        def submit_mutation(self, _command):
            raise AssertionError("failure cleanup must not submit a direct API mutation")

    class Observer:
        def __init__(self, _desktop) -> None:
            pass

        def begin(self) -> None:
            pass

        def close(self) -> None:
            pass

    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        runtime=Runtime(),
        desktop=SimpleNamespace(app=app),
        second_desktop=SimpleNamespace(
            window=real_main_window,
            load_view=lambda *_args, **_kwargs: real_main_window._v2_cloud_snapshot,
        ),
    )
    probe.transport_observer = harness.HttpTransportObserver()
    probe.performance_invocation = {
        "dataset": "production",
        "network": "normal",
        "sample_index": 1,
        "_raw_output_path_sha256": "b" * 64,
    }
    real_main_window._v2_view_mode = ViewMode.CONTRACT_LEDGER
    real_main_window._nav_scope = Scope("project_id", "project-a")
    real_main_window._v2_cloud_row_metadata = {}
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        revision="contract_ledger:1",
        content_hash="a" * 64,
    )
    real_main_window._costflow_db = SimpleNamespace(close=lambda: None)
    real_main_window._v2_cloud_runtime = object()
    real_main_window._v2_cloud_active_mutation = None
    real_main_window._v2_cloud_mutation_worker = None
    real_main_window._v2_cloud_mutation_queue = []
    real_main_window._v2_cloud_last_mutation_error = ""
    real_main_window._v2_top_toolbar.btn_master_add_row.setEnabled(True)
    monkeypatch.setattr(authority, "Phase3ProjectionObserver", Observer)
    monkeypatch.setattr(probe, "_await_current_permission_snapshot", lambda: None)
    def publish_authoritative_snapshot(*_args, **_kwargs) -> None:
        real_main_window._v2_cloud_snapshot = SimpleNamespace(
            revision="contract_ledger:1",
            content_hash="a" * 64,
        )

    monkeypatch.setattr(probe, "_await_authoritative_view", publish_authoritative_snapshot)
    monkeypatch.setattr(
        real_main_window,
        "_v2_request_authoritative_view",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        real_main_window,
        "_v2_guard_edit",
        lambda *_args, **_kwargs: failure != "guard",
    )

    class _Signal:
        def connect(self, *_args) -> None:
            return None

        def disconnect(self, *_args) -> None:
            return None

    class RunningWorker:
        changed = _Signal()
        completed = _Signal()

        def isRunning(self) -> bool:
            return True

    real_main_window._v2_cloud_change_worker = RunningWorker()

    def submit_action(**_kwargs) -> bool:
        if failure == "submit":
            return False
        if failure != "async":
            raise AssertionError("guard rejection must not call submit")
        real_main_window._v2_cloud_active_mutation = {
            "operation": "upsert",
            "command": SimpleNamespace(client_mutation_id="mutation-1"),
        }
        real_main_window._v2_cloud_mutation_worker = RunningWorker()

        def fail() -> None:
            real_main_window._v2_cloud_active_mutation = None
            real_main_window._v2_cloud_mutation_worker = None
            real_main_window._v2_cloud_last_mutation_error = message

        QTimer.singleShot(0, fail)
        return True

    monkeypatch.setattr(
        real_main_window,
        "_v2_submit_authoritative_action",
        submit_action,
    )
    operation = {
        "operation_id": "view:contract_ledger:create",
        "source": "contract_view_operation",
    }
    binding = probe.operation_binding(operation)

    with pytest.raises(harness.HarnessError, match=message):
        probe.execute_performance_operation(
            operation,
            binding,
            probe.performance_invocation,
        )


def test_performance_lifecycle_preserves_primary_error_when_cleanup_also_fails(
    real_main_window,
) -> None:
    app = QApplication.instance()
    assert app is not None

    with pytest.raises(harness.HarnessError, match="primary-create-failure") as exc_info:
        harness.execute_measured_performance_lifecycle(
            operation_id="view:contract_ledger:create",
            invocation={
                "dataset": "production",
                "network": "normal",
                "sample_index": 1,
            },
            app=app,
            transport_observer=harness.HttpTransportObserver(),
            prepare=lambda: {"prepared": True},
            ui_action=lambda: (_ for _ in ()).throw(harness.HarnessError("primary-create-failure")),
            await_first_stable=lambda: None,
            await_complete=lambda: None,
            capture_state=lambda: {},
            observer_snapshot=_complete_performance_observers,
            cleanup=lambda: (_ for _ in ()).throw(RuntimeError("cleanup-delete-failure")),
            progress_event_times=[],
        )

    assert any(
        "cleanup-delete-failure" in note for note in getattr(exc_info.value, "__notes__", ())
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

    def install_business_transport_bridge():
        observed.setdefault("events", []).append("bridge:install")
        return lambda: observed["events"].append("bridge:restore")

    monkeypatch.setattr(
        harness,
        "_install_business_api_transport_bridge",
        install_business_transport_bridge,
    )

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
    assert first_build["authority_project_id"] == "__org__"
    assert first_build["initial_selected_project_ids"] == ("project-a",)
    assert first_build["cache_path"] == tmp_path / "verified-cloud-snapshot.json"
    assert second_build["account"].account_id == "account-b"
    assert second_build["authority_project_id"] == "__org__"
    assert second_build["initial_selected_project_ids"] == ("project-a",)
    assert second_build["cache_path"] == (
        tmp_path / "second-client" / "verified-cloud-snapshot.json"
    )
    assert observed["events"] == [
        "bridge:install",
        "build:account-a",
        "await:account-a:cost_summary:True",
        "build:account-b",
        "await:account-b:cost_summary:True",
    ]
    assert probe._runtime is runtime
    assert probe.environment_evidence()["backend"] == "postgres_staging"
    assert probe.environment_evidence()["authority_scope"] == "organization"
    probe.close()
    assert observed["closed"] is True
    assert observed["events"][-1] == "bridge:restore"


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
    scope = SimpleNamespace(view_key="flow")
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        scope=scope,
        projection_revision="view-revision-11",
        content_hash="0" * 64,
    )
    real_main_window._v2_cloud_publication_error = "transient authority publication error"
    real_main_window._v2_cloud_change_worker = SimpleNamespace(isRunning=lambda: True)
    second = SimpleNamespace(
        window=real_main_window,
        load_view=lambda view, **_kwargs: loaded.append(view),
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
    from PyQt6.QtCore import QTimer

    QTimer.singleShot(
        0,
        lambda: setattr(
            real_main_window,
            "_v2_cloud_snapshot",
            SimpleNamespace(
                scope=scope,
                projection_revision="view-revision-12",
                content_hash="a" * 64,
            ),
        ),
    )

    state = probe._second_client_import_readback(
        "source_speed_lark",
        {"revision": 12, "source_key": "speed_lark"},
        {
            "authority_revision": "view-revision-12",
            "authority_content_hash": "a" * 64,
        },
    )

    assert loaded == []
    assert state["visible_record_ids"] == ["row-a"]
    assert state["authority_revision"] == 12
    assert state["view_revision"] == "view-revision-12"
    assert state["authority_content_hash"] == "a" * 64


def test_import_primary_readback_refreshes_same_authority_view(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: list[str] = []
    snapshot = SimpleNamespace(
        projection_revision="view-revision-13",
        content_hash="b" * 64,
    )
    desktop = SimpleNamespace(load_view=lambda view: loaded.append(view) or snapshot)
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
        desktop=desktop,
    )
    real_main_window._v2_view_mode = ViewMode.FLOW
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
    state = probe._load_primary_import_view("source_ramp")

    assert loaded == ["flow"]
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
    lifecycle: list[str] = []
    real_main_window._v2_cloud_org_id = "org-a"
    real_main_window._v2_cloud_project_id = "project-a"
    real_main_window._v2_cloud_selected_project_ids = ("project-a",)

    class SecondDesktop:
        def __init__(self) -> None:
            self.window = SimpleNamespace(
                _v2_cloud_org_id="org-a",
                _v2_skip_cloud_change_listener_once=True,
                _v2_cloud_change_worker=SimpleNamespace(isRunning=lambda: True),
            )

        def load_view(self, view, *, keep_change_listener=False):
            assert self.window._v2_cloud_org_id == "org-a"
            assert self.window._v2_cloud_project_id == "project-a"
            assert self.window._v2_cloud_selected_project_ids == ("project-a",)
            lifecycle.append(f"second_preload:{view}:{keep_change_listener}")
            return SimpleNamespace()

    class Runtime:
        @staticmethod
        def observe_job(job_id):
            lifecycle.append(f"observe_job:{job_id}")
            return SimpleNamespace(job_id=job_id, status="succeeded")

    primary_desktop = SimpleNamespace(window=real_main_window)
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
        second_desktop=SecondDesktop(),
        runtime=Runtime(),
        desktop=primary_desktop,
    )
    fixture_path = tmp_path / "off-process.xlsx"
    fixture_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        probe,
        "_fixture_for_import",
        lambda import_type: harness.ProductImportFixture(
            import_type,
            fixture_path,
            "a" * 64,
            "snapshot" if import_type == "source_ramp" else "incremental",
            "other_ramp" if import_type == "source_ramp" else "",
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

    class SnapshotWorker:
        def __init__(self, import_type: str) -> None:
            self.import_type = import_type
            self.running = True

        def isRunning(self) -> bool:
            return self.running

        def cancel(self) -> None:
            lifecycle.append(f"snapshot_cancel:{self.import_type}")

        def wait(self, _milliseconds: int) -> bool:
            lifecycle.append(f"snapshot_wait:{self.import_type}")
            self.running = False
            return True

    def invoke(window, fixture) -> None:
        if fixture.import_type == "source_ramp":
            receipt = {
                "run_id": "ramp-run",
                "operation_id": "ramp-operation",
                "revision": 7,
                "source_batch_id": "ramp-batch",
                "source_key": "ramp",
                "business_changed": False,
                "receipt_status": "audit_only",
                "queued_jobs": [],
            }
        else:
            receipt = {
                "run_id": "off-process-run",
                "operation_id": "off-process-operation",
                "revision": 7,
                "audit_id": "off-process-audit",
                "entity_type": "off_process_cost",
            }
        window._v2_on_business_import_preview(None, receipt)
        QMessageBox.question(window, "confirm", "confirm")
        lifecycle.append(f"confirmed:{fixture.import_type}")
        window._v2_on_business_import_confirmed(None, receipt)
        window._v2_cloud_snapshot_worker = SnapshotWorker(fixture.import_type)

    monkeypatch.setattr(authority_driver, "invoke_import_ui_entry", invoke)
    monkeypatch.setattr(
        authority_driver,
        "_quiesce_live_desktop_for_phase3_action",
        lambda desktop, *, error_code: (
            pytest.fail("unexpected primary desktop")
            if desktop is not primary_desktop
            else lifecycle.append(f"primary_quiesce:{error_code}")
        ),
    )
    monkeypatch.setattr(
        authority_driver,
        "_wait_live_desktop_import_ready",
        lambda desktop, *, quiesce=True: (
            lifecycle.append("second_permission_ready")
            if not quiesce and desktop.window._v2_cloud_change_worker.isRunning()
            else pytest.fail("second import readiness must preserve the live listener")
        ),
    )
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
        if run_id == "ramp-operation":
            lifecycle.append("ramp_jobs_empty")
            return []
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

    progress_event_times: list[float] = []
    result = probe._execute_import_roundtrip(
        "off_process_cost",
        progress_event_times=progress_event_times,
    )

    assert result["visible_record_ids"] == ["off-process-1"]
    assert len(progress_event_times) == 3
    assert progress_event_times == sorted(progress_event_times)
    assert lifecycle == [
        "second_preload:off_process_cost:True",
        "second_permission_ready",
        "primary_quiesce:candidate_import_worker_shutdown_timeout:off_process_cost",
        "confirmed:off_process_cost",
        "run_once:job-fingerprint",
        "run_once:job-split",
        "run_once:job-project",
        "snapshot_cancel:off_process_cost",
        "snapshot_wait:off_process_cost",
        "observe_job:job-project",
        "primary_readback",
        "second_client_readback",
        "export_readback",
    ]

    lifecycle.clear()
    ramp_result = probe._execute_import_roundtrip("source_ramp")

    assert ramp_result["visible_record_ids"] == ["off-process-1"]
    assert lifecycle == [
        "second_preload:flow:True",
        "second_permission_ready",
        "primary_quiesce:candidate_import_worker_shutdown_timeout:source_ramp",
        "confirmed:source_ramp",
        "ramp_jobs_empty",
        "snapshot_cancel:source_ramp",
        "snapshot_wait:source_ramp",
        "primary_readback",
        "second_client_readback",
        "export_readback",
    ]


def test_unresolved_preflight_closes_real_probe_before_failing(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = False
    preflight_calls: list[tuple[str, str]] = []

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
        def prepare_operation(operation):
            preflight_calls.append(("prepare", str(operation.get("operation_id") or "")))

        @staticmethod
        def operation_binding(operation):
            preflight_calls.append(("binding", str(operation.get("operation_id") or "")))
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

    monkeypatch.setattr(
        harness,
        "_build_current_probe",
        lambda _context, _app, **_kwargs: FakeProbe(),
    )
    inventory = json.loads(_inventory(tmp_path / "inventory.json").read_text())
    inventory["operations"] = [
        {
            "operation_id": "view:flow:filter",
            "scenario_id": "view.flow.structure",
            "source": "contract_view_operation",
        }
    ]
    _write_json(tmp_path / "inventory.json", inventory)

    payload = harness.run_harness(
        kind="current",
        contract_path=_contract(tmp_path / "contract.json"),
        fixture_path=_fixture(tmp_path / "fixture.json"),
        entry_inventory_path=tmp_path / "inventory.json",
        runtime_root=ROOT,
        output_path=tmp_path / "observations.json",
    )

    assert closed is True
    assert payload["ready"] is False
    assert payload["entry_operations"][0]["operation_id"] == "view:flow:filter"
    assert payload["entry_operations"][0]["status"] == "RED"
    assert preflight_calls == [
        ("prepare", "view:flow:filter"),
        ("binding", "view:flow:filter"),
    ]


def test_operation_primary_error_survives_probe_cleanup_timeout(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE",
        "candidate_behavior",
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
        def operation_binding(_operation):
            return {
                "target": real_main_window._v2_home_view_buttons["flow"],
                "control_id": "home.view.flow",
                "interaction": {"kind": "click"},
            }

        @staticmethod
        def prepare_operation(_operation):
            return None

        @staticmethod
        def capture_operation_state(_operation):
            raise harness.HarnessError("primary-flow-enter-error")

        @staticmethod
        def close():
            raise RuntimeError("phase3_snapshot_worker_shutdown_timeout")

    monkeypatch.setattr(
        harness,
        "_build_current_probe",
        lambda _context, _app, **_kwargs: FakeProbe(),
    )
    contract = _write_json(
        tmp_path / "contract.json",
        {
            "schema": "costflow.product_behavior_parity.contract.v1",
            "required_views": ["flow"],
            "required_imports": [],
            "runtime_scenarios": [],
        },
    )
    inventory = _write_json(
        tmp_path / "inventory.json",
        {
            "schema": "costflow.product_behavior_entry_inventory.v1",
            "binding": _git_binding(),
            "ready": True,
            "scan_errors": [],
            "operations": [
                {
                    "operation_id": "view:flow:enter",
                    "scenario_id": "view.flow.structure",
                }
            ],
        },
    )

    payload = harness.run_harness(
        kind="current",
        contract_path=contract,
        fixture_path=_fixture(tmp_path / "fixture.json"),
        entry_inventory_path=inventory,
        runtime_root=ROOT,
        output_path=tmp_path / "observations.json",
    )

    errors = payload["runtime_errors"]
    assert any("primary-flow-enter-error" in str(row) for row in errors)
    assert any(
        row.get("kind") == "cleanup" and "phase3_snapshot_worker_shutdown_timeout" in str(row)
        for row in errors
    )


def test_contract_view_and_scenario_preflight_bindings_are_complete(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    rows = [
        GridRow(
            row_id="preflight-beta",
            record_id=2,
            level=0,
            cells={
                "attributed_contract": "CONTRACT-UNIQUE",
                "request_no": "Beta request",
                "payee": "Vendor B",
            },
            raw_cells={
                "attributed_contract": "CONTRACT-UNIQUE",
                "request_no": "Beta request",
                "payee": "Vendor B",
            },
        ),
        GridRow(
            row_id="preflight-alpha",
            record_id=1,
            level=0,
            cells={"request_no": "Alpha request", "payee": "Vendor A"},
            raw_cells={"request_no": "Alpha request", "payee": "Vendor A"},
        ),
    ]
    real_main_window._v2_view_mode = ViewMode.FLOW
    real_main_window._v2_dyn_grid.apply_authoritative_rows(
        rows=rows,
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    real_main_window._v2_base_grid_rows = list(rows)
    real_main_window._v2_grid_header_filters = {}
    real_main_window._v2_grid_header_sorts = {}
    real_main_window._v2_cloud_flow_base_rows = list(rows)
    not_applicable = {
        (view, operation)
        for row in contract["not_applicable_view_operations"]
        for view in row["views"]
        for operation in row["operations"]
    }

    operations = (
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
    )
    for view in contract["required_views"]:
        for operation in operations:
            if (view, operation) in not_applicable:
                continue
            operation_id = f"view:{view}:{operation}"
            spec = harness._operation_family_spec({"operation_id": operation_id})
            assert spec.family
            assert spec.resource_path

    observed_order = []
    probe._await_authoritative_view = lambda view, **_kwargs: observed_order.append(
        ("prepare", view)
    )
    real_main_window._v2_flow_base_is_complete = lambda: True
    operation = {"operation_id": "view:flow:filter"}
    probe.prepare_operation(operation)
    binding = probe.operation_binding(operation)
    observed_order.append(("binding", binding["control_id"]))
    assert observed_order == [("prepare", "flow"), ("binding", "grid.filter")]
    assert binding["interaction"]["kind"] == "grid_header_filter"
    assert binding["interaction"]["selected_value"] == "CONTRACT-UNIQUE"
    _, observation = harness._perform(binding, real_main_window)
    assert observation["interaction_receipt"]["modal_observed"] is True
    assert observation["interaction_receipt"]["selected_value_sha256"] == hashlib.sha256(
        b"CONTRACT-UNIQUE"
    ).hexdigest()
    filtered_state = probe.capture_operation_state(operation)
    assert filtered_state["visible_count"] >= 1
    assert real_main_window._v2_grid_header_filters == {}

    real_main_window._v2_grid_header_sorts = {"request_no": "asc"}
    probe.prepare_operation({"operation_id": "view:flow:search"})
    assert real_main_window._v2_grid_header_sorts == {}
    assert (
        probe.operation_binding({"operation_id": "view:flow:search"})["interaction"]["kind"]
        == "search_query"
    )

    observed_order.clear()
    real_main_window._v2_cloud_flow_query_hash = "query-hash"

    def restore_flow_base_page() -> bool:
        observed_order.append(("restore", "flow"))
        real_main_window._v2_cloud_flow_query_hash = ""
        return True

    monkeypatch.setattr(
        real_main_window,
        "_v2_restore_flow_base_page",
        restore_flow_base_page,
    )
    operation = {"operation_id": "view:flow:sort"}
    probe.prepare_operation(operation)
    binding = probe.operation_binding(operation)
    observed_order.append(("binding", binding["control_id"]))
    assert observed_order == [
        ("restore", "flow"),
        ("prepare", "flow"),
        ("binding", "grid.sort"),
    ]
    assert real_main_window._v2_cloud_flow_query_hash == ""

    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID", "project-a")
    real_main_window._v2_view_mode = ViewMode.PROJECT_BUDGET
    real_main_window._v2_cloud_project_id = "__org__"
    real_main_window._v2_cloud_selected_project_ids = ()
    probe.prepare_operation({"operation_id": "view:project_budget:refresh"})
    assert real_main_window._v2_cloud_project_id == "project-a"
    assert real_main_window._v2_cloud_selected_project_ids == ("project-a",)

    for operation in ("filter", "search", "sort"):
        cost_report_binding = probe.operation_binding(
            {"operation_id": f"view:cost_report:{operation}"}
        )
        assert cost_report_binding["interaction"]["kind"] != "inspect"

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
    real_main_window._v2_on_view_mode_changed(ViewMode.FLOW)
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
    runtime_root = tmp_path / "runtime-root"
    runtime_root.mkdir()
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
    relative_manifest = scenario.resolve().relative_to(
        runtime_root.resolve(), walk_up=True
    )
    monkeypatch.setenv(
        "COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO",
        str(relative_manifest),
    )
    # Window identity has dedicated coverage above. Keep this path-resolution
    # contract independent of which Windows drive pytest selected for tmp_path.
    identity = harness._real_window_identity(real_main_window, runtime_root=ROOT)
    monkeypatch.setattr(
        harness,
        "_real_window_identity",
        lambda _window, *, runtime_root: dict(identity),
    )
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=runtime_root,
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

    class PermissionWorker:
        def __init__(self) -> None:
            self.running_checks = 0

        def isRunning(self) -> bool:
            self.running_checks += 1
            return self.running_checks == 1

    permission_worker = PermissionWorker()
    real_main_window._v2_permission_snapshot_worker = permission_worker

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
    assert permission_worker.running_checks == 2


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
    real_main_window._v2_cloud_snapshot = SimpleNamespace(
        scope=SimpleNamespace(view_key="cost_code"),
        revision="cost_code:7",
        projection_revision="cost_code:7",
        content_hash="a" * 64,
    )
    real_main_window._v2_view_mode = ViewMode.COST_CODE
    real_main_window._v2_cloud_active_mutation = object()
    progress: list[dict[str, object]] = []
    probe._operation_progress_callback = progress.append
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS", "1")
    QTimer.singleShot(
        10,
        lambda: setattr(real_main_window, "_v2_cloud_active_mutation", None),
    )

    probe.prepare_operation(
        {
            "operation_id": "view:cost_code:column_display",
        }
    )

    assert real_main_window._v2_cloud_active_mutation is None
    assert progress
    waiting = progress[-1]
    assert waiting["snapshot_scope"] == "cost_code"
    assert waiting["worker"] == {"present": False, "running": False}
    assert waiting["http"]["request_count"] >= 0
    assert waiting["session"]["lost"] is False
    assert waiting["qt_publication"]["published"] is True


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

    listener_callbacks = []

    class Runtime:
        def submit_mutation(self, _command):
            event = SimpleNamespace(sequence=2)
            real_main_window._v2_cloud_snapshot = SimpleNamespace(
                revision="r2",
                event_sequence=2,
                manifest=SimpleNamespace(revision="r2", content_hash="hash-r2"),
            )
            for callback in tuple(listener_callbacks):
                callback(1, SimpleNamespace(view_key="flow"), event)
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
        event_sequence=1,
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
    listener = SimpleNamespace(
        isRunning=lambda: True,
        changed=SimpleNamespace(
            connect=listener_callbacks.append,
            disconnect=listener_callbacks.remove,
        ),
    )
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
    fixture = tmp_path / "legacy-fixture.xlsx"
    fixture.write_bytes(b"legacy-fixture-manifest-binding")
    signed_fixture = tmp_path / "signed-fixture.xlsx"
    signed_fixture.write_bytes(b"signed-fixture-binding")
    legacy_ramp = tmp_path / "legacy-ramp.zip"
    legacy_ramp.write_bytes(b"one-row-ramp-fixture")
    signed_other_ramp = tmp_path / "other-ramp.csv"
    signed_other_ramp.write_bytes(b"complete-other-ramp")
    signed_construction_ramp = tmp_path / "construction-ramp.csv"
    signed_construction_ramp.write_bytes(b"complete-construction-ramp")
    scenario = _write_json(
        tmp_path / "scenario.json",
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": fixture.name,
                    "sha256": harness._sha256(fixture),
                    "import_mode": "incremental",
                },
                {
                    "import_type": "source_ramp",
                    "file": legacy_ramp.name,
                    "sha256": harness._sha256(legacy_ramp),
                    "import_mode": "snapshot",
                    "form_key": "other_ramp",
                },
            ]
        },
    )
    monkeypatch.delenv("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO", raising=False)
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={
            "import_fixture_manifest": str(scenario),
            "signed_gui_import_fixtures": [
                {
                    "import_type": "source_speed_lark",
                    "file": str(signed_fixture),
                    "sha256": harness._sha256(signed_fixture),
                },
                {
                    "import_type": "source_ramp",
                    "form_key": "construction_ramp",
                    "file": str(signed_construction_ramp),
                    "sha256": harness._sha256(signed_construction_ramp),
                },
                {
                    "import_type": "source_ramp",
                    "form_key": "other_ramp",
                    "file": str(signed_other_ramp),
                    "sha256": harness._sha256(signed_other_ramp),
                },
            ],
        },
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark", "source_ramp"]},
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

    assert probe._fixture_for_import("source_speed_lark") == harness.ProductImportFixture(
        import_type="source_speed_lark",
        path=signed_fixture.resolve(),
        sha256=harness._sha256(signed_fixture),
        import_mode="incremental",
    )
    assert probe._fixture_for_import("source_ramp") == harness.ProductImportFixture(
        import_type="source_ramp",
        path=signed_other_ramp.resolve(),
        sha256=harness._sha256(signed_other_ramp),
        import_mode="snapshot",
        form_key="other_ramp",
    )


def test_old_runtime_binding_is_fixed_to_confirmed_2_1_27() -> None:
    with pytest.raises(harness.HarnessError, match="old runtime binding mismatch"):
        harness._runtime_binding(kind="old", runtime_root=ROOT, inventory={})

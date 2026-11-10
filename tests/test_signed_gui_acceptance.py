from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from costflow.app import signed_gui_acceptance as signed_gui
from costflow.app.bootstrap import dispatch_packaged_mode


def test_packaged_acceptance_version_matches_application() -> None:
    from costflow import __version__

    assert signed_gui.RELEASE_VERSION == __version__


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_sha(value) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _descriptor(path: Path) -> dict[str, object]:
    return {
        "path": str(path.resolve()),
        "size": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _write_json(path: Path, payload: dict) -> Path:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return path


def _operation(
    operation_id: str,
    *,
    source: str = "contract_view_operation",
    inventory_id: str = "",
    static_attributes: dict[str, str] | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "operation_id": operation_id,
        "scenario_id": "shell.actions",
        "source": source,
    }
    if inventory_id:
        row["inventory_id"] = inventory_id
    if static_attributes is not None:
        row["static_attributes"] = static_attributes
    return row


def _action_manifest_inputs() -> tuple[dict, list[dict[str, str]]]:
    operations: list[dict[str, object]] = [
        *(_operation(f"view:{view}:enter") for view in sorted(signed_gui.REQUIRED_VIEWS)),
        *(
            _operation(f"view:flow:{operation}")
            for operation in ("search", "filter", "sort", "refresh", "export")
        ),
        *(
            _operation(f"view:project_info:{operation}")
            for operation in ("edit", "delete", "restore")
        ),
        *(
            _operation(
                f"import:{import_type}:roundtrip",
                source="contract_import_operation",
            )
            for import_type in sorted(signed_gui.REQUIRED_IMPORTS)
        ),
        _operation(
            "inventory:login.primary",
            source="static_inventory",
            inventory_id="login.primary",
            static_attributes={
                "object_name": "Primary",
                "path": "costflow/views/cloud_login_dialog.py",
            },
        ),
        *(
            _operation(
                f"inventory:{action_id}",
                source="static_inventory",
                inventory_id=action_id,
                static_attributes={
                    "action_id": action_id,
                    "path": "costflow/views/shell/top_menu_bar.py",
                },
            )
            for action_id in (
                "manual_import.format_help",
                "source_row.open_link",
                "clipboard.copy_cell",
                "language.toggle",
            )
        ),
    ]
    return (
        {
            "schema": signed_gui.ENTRY_INVENTORY_SCHEMA,
            "operations": operations,
        },
        [
            {
                "operation_id": str(operation["operation_id"]),
                "status": "UNCHANGED",
            }
            for operation in operations
        ],
    )


def test_action_manifest_is_derived_from_green_semantic_operation_ids() -> None:
    operation_manifest, operation_matrix = _action_manifest_inputs()

    result = signed_gui.build_action_manifest(
        operation_manifest=operation_manifest,
        candidate_operation_matrix=operation_matrix,
    )

    assert result["content_sha256"] == _canonical_sha(
        {
            "schema": signed_gui.ACTION_MANIFEST_SCHEMA,
            "actions": result["actions"],
        }
    )
    assert {row["category"] for row in result["actions"]} == set(
        signed_gui.INNER_REQUIRED_CATEGORIES
    )
    assert {row["operation_id"] for row in result["actions"] if row["category"] == "views_14"} == {
        f"view:{view}:enter" for view in signed_gui.REQUIRED_VIEWS
    }
    assert {
        row["operation_id"]
        for row in result["actions"]
        if row["category"] == "imports_11_export" and row["operation_id"].startswith("import:")
    } == {f"import:{import_type}:roundtrip" for import_type in signed_gui.REQUIRED_IMPORTS}
    assert {
        row["variant"] for row in result["actions"] if row["category"] == "ramp_forms_2_preview"
    } == set(signed_gui.RAMP_FORMS)


def test_action_manifest_fails_closed_when_semantic_action_id_is_missing() -> None:
    operation_manifest, operation_matrix = _action_manifest_inputs()
    operation_manifest["operations"] = [
        row
        for row in operation_manifest["operations"]
        if row.get("static_attributes", {}).get("action_id") != "source_row.open_link"
    ]

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="signed_action_static_identity_not_unique:source_row.open_link:0",
    ):
        signed_gui.build_action_manifest(
            operation_manifest=operation_manifest,
            candidate_operation_matrix=operation_matrix,
        )


def _build_plan(tmp_path: Path) -> tuple[Path, str, str, dict]:
    import_fixture_rows: list[dict[str, object]] = []
    staged_import_rows: list[dict[str, object]] = []
    identities = [
        *(
            (import_type, "")
            for import_type in sorted(signed_gui.REQUIRED_IMPORTS - {"source_ramp"})
        ),
        *(("source_ramp", form_key) for form_key in sorted(signed_gui.RAMP_FORMS)),
    ]
    for import_type, form_key in identities:
        suffix = f"-{form_key}" if form_key else ""
        fixture_path = tmp_path / f"{import_type}{suffix}.csv"
        fixture_path.write_text(
            f"fixture,{import_type},{form_key or 'default'}\n",
            encoding="utf-8",
        )
        common: dict[str, object] = {
            "import_type": import_type,
            "size": fixture_path.stat().st_size,
            "sha256": _sha256(fixture_path),
        }
        if form_key:
            common["form_key"] = form_key
        import_fixture_rows.append({**common, "file": fixture_path.name})
        staged_import_rows.append({**common, "path": str(fixture_path.resolve())})
    fixture = _write_json(
        tmp_path / "fixture.json",
        {
            "schema": "costflow.product_behavior_fixture.v1",
            "production": False,
            "signed_gui_import_fixtures": import_fixture_rows,
        },
    )
    operations: list[dict[str, object]] = [
        *(_operation(f"view:{view}:enter") for view in sorted(signed_gui.REQUIRED_VIEWS)),
        _operation("view:flow:search"),
        _operation("view:project_info:edit"),
        _operation("view:flow:refresh"),
        _operation("view:flow:export"),
        *(
            _operation(
                f"import:{import_type}:roundtrip",
                source="contract_import_operation",
            )
            for import_type in sorted(signed_gui.REQUIRED_IMPORTS)
        ),
        _operation(
            "inventory:login.primary",
            source="static_inventory",
            inventory_id="login.primary",
        ),
        _operation(
            "inventory:shell.help",
            source="static_inventory",
            inventory_id="shell.help",
        ),
        _operation(
            "inventory:grid.copy",
            source="static_inventory",
            inventory_id="grid.copy",
        ),
        _operation(
            "inventory:language.toggle",
            source="static_inventory",
            inventory_id="language.toggle",
        ),
    ]
    operation_manifest = _write_json(
        tmp_path / "operations.json",
        {
            "schema": signed_gui.ENTRY_INVENTORY_SCHEMA,
            "binding": {"commit": "a" * 40, "tree": "b" * 40},
            "reference_role": "CURRENT_CANDIDATE",
            "operations": operations,
            "not_applicable_operations": [],
            "scan_errors": [],
            "ready": True,
        },
    )
    runtime_unsigned = {
        "schema": signed_gui.RUNTIME_MANIFEST_SCHEMA,
        "ready": True,
        "errors": [],
        "binding": {
            "old": {"commit": "c" * 40, "tree": "d" * 40},
            "current": {"commit": "a" * 40, "tree": "b" * 40},
        },
        "inputs": {"current_entry_inventory": _descriptor(operation_manifest)},
        "runtime_required": {
            "old": {"operation_ids": [], "scenario_ids": []},
            "current": {
                "operation_ids": [str(row["operation_id"]) for row in operations],
                "scenario_ids": [],
            },
        },
        "satisfied_without_runtime": [],
    }
    runtime_manifest = _write_json(
        tmp_path / "runtime.json",
        {
            **runtime_unsigned,
            "content_fingerprint": _canonical_sha(runtime_unsigned),
        },
    )
    binding = {
        "release_version": signed_gui.RELEASE_VERSION,
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": "C:/immutable/source.tar",
        "source_archive_sha256": "e" * 64,
        "migration_ledger_hash": "f" * 64,
        "canonical_snapshot_sha256": "1" * 64,
        "fixture_manifest_sha256": "6" * 64,
        "runtime_manifest_sha256": "7" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }

    def action(
        receipt_id: str,
        category: str,
        operation_id: str,
        *,
        semantic_id: str | None = None,
        variant: str = "",
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "receipt_id": receipt_id,
            "category": category,
            "operation_id": operation_id,
            "semantic_control_id": semantic_id or operation_id,
            "target": {"kind": "window_attr", "attribute": "test_button"},
            "interaction": {"kind": "click"},
        }
        if variant:
            payload["variant"] = variant
        return payload

    actions: list[dict[str, object]] = [
        action(
            "login",
            "login",
            "inventory:login.primary",
            semantic_id="login.primary",
        ),
        action(
            "login-empty",
            "error_dialogs_diagnostics",
            "inventory:login.primary",
            semantic_id="login.primary",
            variant="empty_credentials",
        ),
        *(
            action(f"view-{view}", "views_14", f"view:{view}:enter")
            for view in sorted(signed_gui.REQUIRED_VIEWS)
        ),
        action(
            "shell-help",
            "menus_toolbars_context",
            "inventory:shell.help",
            semantic_id="shell.help",
        ),
        action("search", "search_filter_sort", "view:flow:search"),
        action("edit", "edit_delete_restore", "view:project_info:edit"),
        action(
            "copy",
            "link_copy",
            "inventory:grid.copy",
            semantic_id="grid.copy",
        ),
        *(
            action(
                f"import-{import_type}",
                "imports_11_export",
                f"import:{import_type}:roundtrip",
            )
            for import_type in sorted(signed_gui.REQUIRED_IMPORTS)
        ),
        action("export", "imports_11_export", "view:flow:export"),
        action(
            "ramp-other",
            "ramp_forms_2_preview",
            "import:source_ramp:roundtrip",
            variant="other_ramp",
        ),
        action(
            "ramp-construction",
            "ramp_forms_2_preview",
            "import:source_ramp:roundtrip",
            variant="construction_ramp",
        ),
        action(
            "language",
            "languages_zh_en",
            "inventory:language.toggle",
            semantic_id="language.toggle",
        ),
        action("revision", "revision_hash_sse", "view:flow:refresh"),
    ]
    action_unsigned = {
        "schema": signed_gui.ACTION_MANIFEST_SCHEMA,
        "actions": actions,
    }
    action_manifest = {
        **action_unsigned,
        "content_sha256": _canonical_sha(action_unsigned),
    }
    candidate = _write_json(
        tmp_path / "candidate.json",
        {
            "schema": signed_gui.CANDIDATE_SCHEMA,
            "evidence_type": "candidate_behavior",
            "evidence_phase": "candidate_behavior",
            "status": "GREEN",
            "ready": True,
            "candidate_behavior_ready": True,
            "release_version": signed_gui.RELEASE_VERSION,
            "release_binding": binding,
            "signed_gui_input_binding": {
                "candidate_fixture": _descriptor(fixture),
                "runtime_required_manifest": _descriptor(runtime_manifest),
                "operation_manifest": _descriptor(operation_manifest),
            },
            "entry_operation_matrix": [
                {
                    "operation_id": str(row["operation_id"]),
                    "status": "UNCHANGED",
                }
                for row in operations
            ],
            "signed_gui_action_manifest": action_manifest,
        },
    )
    challenge = "4" * 64
    plan = {
        "schema": signed_gui.PLAN_SCHEMA,
        "release_version": signed_gui.RELEASE_VERSION,
        "challenge_sha256": hashlib.sha256(challenge.encode("ascii")).hexdigest(),
        "binding": binding,
        "candidate_endpoint": {
            "business_api_url": "http://127.0.0.1:18080/business-api",
            "supabase_url": "http://localhost:18080",
            "admin_api_url": "http://[::1]:18080/admin-api",
            "database_fingerprint": binding["database_fingerprint"],
            "environment": "disposable",
            "production": False,
        },
        "inputs": {
            "candidate_behavior": _descriptor(candidate),
            "fixture_manifest": _descriptor(fixture),
            "runtime_manifest": _descriptor(runtime_manifest),
            "operation_manifest": _descriptor(operation_manifest),
        },
        "import_fixtures": staged_import_rows,
        "credential_refs": {
            "username": {
                "kind": "env",
                "name": "COSTFLOW_SIGNED_GUI_USERNAME",
            },
            "password": {
                "kind": "env",
                "name": "COSTFLOW_SIGNED_GUI_PASSWORD",
            },
            "anon_key": {
                "kind": "dpapi_ref",
                "service": "CostFlowPhase8",
                "account": "candidate-anon",
            },
        },
    }
    plan_path = _write_json(tmp_path / "plan.json", plan)
    return plan_path, _sha256(plan_path), challenge, plan


def test_load_plan_reopens_every_input_and_accepts_exact_matrix(tmp_path: Path) -> None:
    path, sha256, challenge, _payload = _build_plan(tmp_path)

    plan = signed_gui.load_plan(
        plan_path=path,
        expected_sha256=sha256,
        challenge=challenge,
    )

    assert plan.binding["commit"] == "a" * 40
    assert plan.endpoint["business_api_url"].startswith("http://127.0.0.1:")
    assert set(plan.inputs) == {
        "candidate_behavior",
        "fixture_manifest",
        "runtime_manifest",
        "operation_manifest",
    }
    assert {action["category"] for action in plan.actions} == set(
        signed_gui.INNER_REQUIRED_CATEGORIES
    )
    assert plan.credential_refs["password"].name == "COSTFLOW_SIGNED_GUI_PASSWORD"
    assert plan.credential_refs["anon_key"].kind == "dpapi_ref"


@pytest.mark.parametrize("field", ["plan", "binding"])
def test_load_plan_rejects_historical_release_version(tmp_path: Path, field: str) -> None:
    path, _old_sha, challenge, payload = _build_plan(tmp_path)
    target = payload if field == "plan" else payload["binding"]
    target["release_version"] = "2.2.2"
    _write_json(path, payload)

    with pytest.raises(signed_gui.SignedGuiAcceptanceError, match="release_version_invalid"):
        signed_gui.load_plan(
            plan_path=path, expected_sha256=_sha256(path), challenge=challenge,
        )


def test_load_plan_rejects_production_or_non_loopback_endpoint(tmp_path: Path) -> None:
    path, _sha256_value, challenge, payload = _build_plan(tmp_path)
    payload["candidate_endpoint"]["business_api_url"] = "https://api.costflowx.com/business-api"
    _write_json(path, payload)

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="business_api_url_not_loopback",
    ):
        signed_gui.load_plan(
            plan_path=path,
            expected_sha256=_sha256(path),
            challenge=challenge,
        )


def test_load_plan_rejects_inline_credentials(tmp_path: Path) -> None:
    path, _sha256_value, challenge, payload = _build_plan(tmp_path)
    payload["credential_refs"]["password"]["password"] = "must-not-be-embedded"
    _write_json(path, payload)

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="inline_secret_forbidden",
    ):
        signed_gui.load_plan(
            plan_path=path,
            expected_sha256=_sha256(path),
            challenge=challenge,
        )


def test_load_plan_rejects_tampered_operation_manifest(tmp_path: Path) -> None:
    path, sha256, challenge, payload = _build_plan(tmp_path)
    operation_path = Path(payload["inputs"]["operation_manifest"]["path"])
    operation_path.write_text("{}\n", encoding="utf-8")

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="operation_manifest_size_mismatch|operation_manifest_sha256_mismatch",
    ):
        signed_gui.load_plan(
            plan_path=path,
            expected_sha256=sha256,
            challenge=challenge,
        )


def test_load_plan_rejects_missing_ramp_form_variant(tmp_path: Path) -> None:
    path, _sha256_value, challenge, payload = _build_plan(tmp_path)
    candidate_path = Path(payload["inputs"]["candidate_behavior"]["path"])
    candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    manifest = candidate["signed_gui_action_manifest"]
    manifest["actions"] = [
        row for row in manifest["actions"] if row["receipt_id"] != "ramp-construction"
    ]
    unsigned = dict(manifest)
    unsigned.pop("content_sha256")
    manifest["content_sha256"] = _canonical_sha(unsigned)
    _write_json(candidate_path, candidate)
    payload["inputs"]["candidate_behavior"] = _descriptor(candidate_path)
    _write_json(path, payload)

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="action_manifest_ramp_forms_incomplete",
    ):
        signed_gui.load_plan(
            plan_path=path,
            expected_sha256=_sha256(path),
            challenge=challenge,
        )


def test_perform_qt_action_uses_real_button_signal(qapp) -> None:
    from PyQt6.QtWidgets import QMainWindow, QPushButton

    window = QMainWindow()
    button = QPushButton("Run", window)
    window.test_button = button
    window.setCentralWidget(button)
    window.show()
    qapp.processEvents()
    action = {
        "receipt_id": "button",
        "category": "menus_toolbars_context",
        "operation_id": "inventory:shell.help",
        "semantic_control_id": "shell.help",
        "target": {"kind": "window_attr", "attribute": "test_button"},
        "interaction": {"kind": "click", "settle_seconds": 0.01},
    }

    receipt = signed_gui._perform_qt_action(window, action)

    assert receipt["result"] == "PASS"
    assert receipt["signal_count"] == 1
    assert receipt["target_before"]["class_name"] == "QPushButton"
    assert receipt["target_after"]["text"] == "Run"
    window.close()


def test_signed_gui_driver_uses_supported_cloud_startup_gate_arguments() -> None:
    from costflow.app.controllers.cloud_authority import run_cloud_startup_gate

    tree = ast.parse(inspect.getsource(signed_gui._drive_real_signed_window))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_cloud_startup_gate"
    ]

    assert len(calls) == 1
    supported = set(inspect.signature(run_cloud_startup_gate).parameters)
    assert {keyword.arg for keyword in calls[0].keywords} <= supported
    source = inspect.getsource(signed_gui._drive_real_signed_window)
    assert "QApplication.topLevelWidgets()" in source
    assert "real_login_window_not_observed" in source
    assert 'print(f"SIGNED_GUI_ACTION start {receipt_id}", flush=True)' in source
    assert 'print(f"SIGNED_GUI_ACTION done {receipt_id}", flush=True)' in source
    assert 'stop_authority("window closed")' in source
    acceptance_source = inspect.getsource(signed_gui.run_signed_gui_acceptance)
    assert "pyi_splash.close()" in acceptance_source
    cli_source = inspect.getsource(signed_gui.run_cli)
    assert 'print(f"SIGNED_GUI_ERROR {exc}", file=sys.stderr, flush=True)' in cli_source


def test_perform_qt_action_drives_real_context_menu_by_semantic_id(qapp) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QMainWindow, QMenu, QTableWidget, QTableWidgetItem

    window = QMainWindow()
    grid = QTableWidget(1, 1, window)
    grid.setItem(0, 0, QTableWidgetItem("copy me"))
    grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    window._v2_dyn_grid = grid
    triggered: list[str] = []

    def show_menu(pos) -> None:
        menu = QMenu(grid)
        copy = menu.addAction("Copy")
        copy.setProperty("costflow_action_id", "clipboard.copy_cell")
        copy.triggered.connect(lambda: triggered.append("copy"))
        menu.exec(grid.viewport().mapToGlobal(pos))

    grid.customContextMenuRequested.connect(show_menu)
    window.setCentralWidget(grid)
    window.show()
    qapp.processEvents()
    action = {
        "receipt_id": "copy",
        "category": "link_copy",
        "operation_id": "inventory:grid.copy",
        "semantic_control_id": "grid.copy",
        "target": {
            "kind": "grid_context_action",
            "action_id": "clipboard.copy_cell",
        },
        "interaction": {"kind": "context_trigger"},
    }

    receipt = signed_gui._perform_qt_action(window, action)

    assert receipt["result"] == "PASS"
    assert receipt["signal_count"] == 1
    assert receipt["interaction"] == "context_trigger"
    assert triggered == ["copy"]
    window.close()


def test_perform_qt_action_drives_ramp_form_file_and_preview_cancel(
    qapp,
    tmp_path: Path,
    monkeypatch,
) -> None:
    # This acceptance test intentionally exercises real nested Qt dialogs.
    # Undo the suite-wide non-blocking dialog stubs installed by conftest.
    monkeypatch.undo()
    from PyQt6 import QtCore
    from PyQt6.QtCore import QEvent, QObject, Qt, QThread, QTimer
    from PyQt6.QtGui import QAction
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QDialog,
        QFileDialog,
        QInputDialog,
        QMainWindow,
        QMenu,
        QMessageBox,
        QTableWidget,
        QTableWidgetItem,
    )

    from costflow.views.startup_dialog import StartupDialog

    fixture = tmp_path / "ramp.csv"
    fixture.write_text("Receipts Link,Amount\nhttps://example.test/r,1\n", encoding="utf-8")
    window = QMainWindow()

    def on_import(source_key: str) -> bool:
        assert source_key == "ramp"
        _choice, accepted = QInputDialog.getItem(
            window,
            "Ramp Form",
            "Choose form",
            ["Other Ramp", "Construction Ramp"],
            0,
            False,
        )
        if not accepted:
            return False
        dialog = QFileDialog(window, "Choose Ramp")
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        if dialog.exec() != QFileDialog.DialogCode.Accepted:
            return False
        decision = QMessageBox.question(
            window,
            "Confirm Data Source Import",
            "Preview is ready",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if decision == QMessageBox.StandardButton.Cancel:
            QMessageBox.information(window, "Import Cancelled", "The preview was cancelled.")
        return False

    entry = QAction("Import source", window)
    entry.setProperty("costflow_action_id", "manual_import.source_file")

    def open_startup() -> None:
        StartupDialog(window, on_import=on_import).exec()

    entry.triggered.connect(open_startup)
    window.addAction(entry)
    window.show()
    qapp.processEvents()
    diagnostic_path = str(os.environ.get("COSTFLOW_R0_SAMPLE_RECEIPT") or "").strip()
    causal_injection = str(os.environ.get("COSTFLOW_R0_CAUSAL_INJECTION") or "").strip()
    ownership_injection = str(
        os.environ.get("COSTFLOW_R0_CALLBACK_OWNERSHIP_INJECTION") or ""
    ).strip()
    modal_lifecycle: list[dict[str, object]] = []
    callback_ownership: list[dict[str, object]] = []
    stale_callbacks: list[object] = []
    action_phase = {"owner": "SETUP"}
    original_qtimer = QTimer
    original_time = signed_gui.time
    clock_offset = {"seconds": 0.0}

    def execute_stale_callback() -> None:
        modal = qapp.activeModalWidget()
        callback = stale_callbacks.pop(0)
        callback_ownership.append(
            {
                "event": "callback_executed",
                "callback_owner": "A",
                "current_action_owner": action_phase["owner"],
                "modal_class_name": type(modal).__name__ if modal is not None else "",
                "modal_title": str(modal.windowTitle() or "") if modal is not None else "",
                "modal_visible_before": bool(modal.isVisible()) if modal is not None else False,
            }
        )
        callback()
        modal_visible_after = bool(modal.isVisible()) if modal is not None else False
        callback_ownership.append(
            {
                "event": "callback_returned",
                "callback_owner": "A",
                "current_action_owner": action_phase["owner"],
                "modal_visible_after": modal_visible_after,
            }
        )
        if not modal_visible_after:
            clock_offset["seconds"] = signed_gui._IMPORT_MODAL_TIMEOUT_SECONDS + 1.0

    class _R0ModalTrace(QObject):
        def eventFilter(self, watched, event):  # noqa: N802
            if isinstance(watched, QDialog) and event.type() in {
                QEvent.Type.Show,
                QEvent.Type.Hide,
                QEvent.Type.Close,
            }:
                parent = watched.parentWidget()
                qt_thread = QThread.currentThread()
                modal_lifecycle.append(
                    {
                        "event": event.type().name,
                        "class_name": type(watched).__name__,
                        "object_name": str(watched.objectName() or ""),
                        "window_title": str(watched.windowTitle() or ""),
                        "parent_class_name": type(parent).__name__ if parent is not None else "",
                        "parent_object_name": (
                            str(parent.objectName() or "") if parent is not None else ""
                        ),
                        "python_thread_id": threading.get_ident(),
                        "qt_thread_object_name": str(qt_thread.objectName() or ""),
                    }
                )
                if (
                    ownership_injection
                    and event.type() == QEvent.Type.Show
                    and str(watched.windowTitle() or "") == "Import Cancelled"
                ):
                    callback_ownership.append(
                        {
                            "event": "modal_shown",
                            "action_owner": action_phase["owner"],
                            "modal_class_name": type(watched).__name__,
                            "modal_title": str(watched.windowTitle() or ""),
                            "modal_visible": bool(watched.isVisible()),
                        }
                    )
                    original_qtimer.singleShot(0, execute_stale_callback)
            return False

    trace = _R0ModalTrace(window)
    qapp.installEventFilter(trace)
    if ownership_injection:
        if ownership_injection != "release_A_callback_during_B_cancelled_modal":
            raise AssertionError(
                f"unsupported R0 callback ownership injection: {ownership_injection}"
            )
        if causal_injection:
            raise AssertionError("R0 causal injections must be mutually exclusive")

        class _OwnershipTracingTimer:
            def __new__(cls, *args, **kwargs):
                return original_qtimer(*args, **kwargs)

            @staticmethod
            def singleShot(milliseconds: int, callback) -> None:  # noqa: N802
                if getattr(callback, "__name__", "") == "close_followup_modal":
                    callback_ownership.append(
                        {
                            "event": "callback_registered",
                            "callback_owner": action_phase["owner"],
                            "callback_name": callback.__name__,
                            "callback_id": id(callback),
                            "delay_ms": milliseconds,
                        }
                    )
                    stale_callbacks.append(callback)
                    return
                original_qtimer.singleShot(milliseconds, callback)

        monkeypatch.setattr(QtCore, "QTimer", _OwnershipTracingTimer)
        grid = QTableWidget(1, 1, window)
        grid.setItem(0, 0, QTableWidgetItem("copy me"))
        grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        window._v2_dyn_grid = grid

        def show_context_menu(pos) -> None:
            menu = QMenu(grid)
            copy = menu.addAction("Copy")
            copy.setProperty("costflow_action_id", "clipboard.copy_cell")
            menu.exec(grid.viewport().mapToGlobal(pos))

        grid.customContextMenuRequested.connect(show_context_menu)
        window.setCentralWidget(grid)
        qapp.processEvents()
        action_phase["owner"] = "A"
        context_receipt = signed_gui._perform_qt_action(
            window,
            {
                "receipt_id": "ownership-action-A",
                "category": "link_copy",
                "operation_id": "inventory:grid.copy",
                "semantic_control_id": "grid.copy",
                "target": {
                    "kind": "grid_context_action",
                    "action_id": "clipboard.copy_cell",
                },
                "interaction": {"kind": "context_trigger"},
            },
        )
        callback_ownership.append(
            {
                "event": "action_finished",
                "action_owner": "A",
                "result": context_receipt["result"],
                "pending_callback_count": len(stale_callbacks),
            }
        )
        if len(stale_callbacks) != 1:
            raise AssertionError(
                f"expected one pending action-A callback, found {len(stale_callbacks)}"
            )
        monkeypatch.setattr(
            signed_gui,
            "time",
            SimpleNamespace(
                monotonic=lambda: original_time.monotonic() + clock_offset["seconds"],
                perf_counter=original_time.perf_counter,
                sleep=original_time.sleep,
            ),
        )
    if causal_injection:
        if causal_injection != "queued_clock_jump_after_entry":
            raise AssertionError(f"unsupported R0 causal injection: {causal_injection}")
        original_time = signed_gui.time
        clock_offset = {"seconds": 0.0}
        injected_time = SimpleNamespace(
            monotonic=lambda: original_time.monotonic() + clock_offset["seconds"],
            perf_counter=original_time.perf_counter,
            sleep=original_time.sleep,
        )
        monkeypatch.setattr(signed_gui, "time", injected_time)
        QTimer.singleShot(
            35,
            lambda: clock_offset.__setitem__(
                "seconds", signed_gui._IMPORT_MODAL_TIMEOUT_SECONDS + 1.0
            ),
        )
    action = {
        "receipt_id": "ramp-other",
        "category": "ramp_forms_2_preview",
        "operation_id": "import:source_ramp:roundtrip",
        "semantic_control_id": "import:source_ramp:roundtrip",
        "variant": "other_ramp",
        "target": {
            "kind": "import_operation",
            "import_type": "source_ramp",
            "form_key": "other_ramp",
            "entry_kind": "source_dialog",
            "action_id": "manual_import.source_file",
            "source_key": "ramp",
        },
        "interaction": {"kind": "import_preview_cancel"},
    }

    receipt = None
    caught = None
    # Keep queued work from earlier Qt checks outside this action's formal
    # modal-driver deadline and watchdog accounting.
    if not ownership_injection:
        QTest.qWait(50)
    action_phase["owner"] = "B"
    if ownership_injection:
        callback_ownership.append({"event": "action_started", "action_owner": "B"})
    try:
        receipt = signed_gui._perform_qt_action(
            window,
            action,
            import_fixture={
                "import_type": "source_ramp",
                "form_key": "other_ramp",
                "path": str(fixture),
                "size": fixture.stat().st_size,
                "sha256": _sha256(fixture),
            },
        )
    except Exception as exc:  # diagnostic receipt must survive the RED path
        caught = exc
    finally:
        qapp.removeEventFilter(trace)
        if diagnostic_path:
            try:
                import psutil

                child_processes = [
                    {"pid": child.pid, "name": child.name()}
                    for child in psutil.Process().children(recursive=True)
                    if child.is_running()
                ]
            except (ImportError, OSError):
                child_processes = []
            python_threads = [
                {
                    "name": thread.name,
                    "ident": thread.ident,
                    "daemon": thread.daemon,
                    "alive": thread.is_alive(),
                }
                for thread in threading.enumerate()
            ]
            visible_dialogs = [
                {
                    "class_name": type(widget).__name__,
                    "object_name": str(widget.objectName() or ""),
                    "window_title": str(widget.windowTitle() or ""),
                    "visible": bool(widget.isVisible()),
                }
                for widget in qapp.topLevelWidgets()
                if isinstance(widget, QDialog) and widget.isVisible()
            ]
            diagnostic = {
                "schema": "costflow.r0.qt_sample.v1",
                "node": (
                    "tests/test_signed_gui_acceptance.py::"
                    "test_perform_qt_action_drives_ramp_form_file_and_preview_cancel"
                ),
                "causal_injection": causal_injection or None,
                "formal_timeout_seconds": signed_gui._IMPORT_MODAL_TIMEOUT_SECONDS,
                "formal_timeout_changed": False,
                "result": "PASS" if caught is None else "RED",
                "error_type": type(caught).__name__ if caught is not None else None,
                "error": str(caught) if caught is not None else None,
                "modal_lifecycle": modal_lifecycle,
                "modal_sequence": list(receipt["modal_sequence"]) if receipt else [],
                "python_threads_after": python_threads,
                "watchdog_threads_after": [
                    row
                    for row in python_threads
                    if row["name"] == "costflow-signed-gui-modal-watchdog" and row["alive"]
                ],
                "visible_qt_dialogs_after": visible_dialogs,
                "child_processes_at_teardown": child_processes,
                "callback_ownership": callback_ownership,
            }
            Path(diagnostic_path).write_text(
                json.dumps(diagnostic, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
                newline="\n",
            )
    if caught is not None:
        raise caught
    assert receipt is not None

    assert receipt["result"] == "PASS"
    assert receipt["preview_cancelled"] is True
    assert receipt["fixture"]["form_key"] == "other_ramp"
    assert {row["operation"] for row in receipt["modal_sequence"]} >= {
        "click_source_import:ramp",
        "select_form:other_ramp",
        "select_bound_fixture",
        "cancel_preview",
        "acknowledge_cancelled",
        "close_after_cancel",
    }
    assert not any(
        thread.name == "costflow-signed-gui-modal-watchdog" and thread.is_alive()
        for thread in threading.enumerate()
    )
    window.close()


def test_perform_qt_action_bounds_stalled_import_modal_driver(
    qapp,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.undo()
    from PyQt6 import QtCore
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QDialog, QMainWindow, QPushButton, QVBoxLayout

    class _DisconnectedSignal:
        def connect(self, _callback) -> None:
            return None

    class _StarvedTimer:
        def __init__(self, _parent=None) -> None:
            self.timeout = _DisconnectedSignal()

        @staticmethod
        def singleShot(_milliseconds: int, _callback) -> None:  # noqa: N802
            return None

        def setSingleShot(self, _single_shot: bool) -> None:  # noqa: N802
            return None

        def start(self, _milliseconds: int) -> None:
            return None

        def stop(self) -> None:
            return None

    monkeypatch.setattr(QtCore, "QTimer", _StarvedTimer)
    monkeypatch.setattr(
        signed_gui,
        "_IMPORT_MODAL_TIMEOUT_SECONDS",
        0.05,
        raising=False,
    )
    fixture = tmp_path / "ramp.csv"
    fixture.write_text("Receipts Link,Amount\nhttps://example.test/r,1\n", encoding="utf-8")
    window = QMainWindow()
    opened_dialogs: list[QDialog] = []

    class StartupDialog(QDialog):
        def __init__(self) -> None:
            super().__init__(window)
            layout = QVBoxLayout(self)
            source_button = QPushButton("Ramp", self)
            source_button.setProperty("costflow_action_id", "source_import.ramp")
            layout.addWidget(source_button)

    entry = QAction("Import source", window)
    entry.setProperty("costflow_action_id", "manual_import.source_file")

    def open_stalled_dialog() -> None:
        dialog = StartupDialog()
        opened_dialogs.append(dialog)
        dialog.exec()

    entry.triggered.connect(open_stalled_dialog)
    window.addAction(entry)
    window.show()
    qapp.processEvents()
    action = {
        "receipt_id": "ramp-stalled",
        "category": "ramp_forms_2_preview",
        "operation_id": "import:source_ramp:roundtrip",
        "semantic_control_id": "import:source_ramp:roundtrip",
        "variant": "other_ramp",
        "target": {
            "kind": "import_operation",
            "import_type": "source_ramp",
            "form_key": "other_ramp",
            "entry_kind": "source_dialog",
            "action_id": "manual_import.source_file",
            "source_key": "ramp",
        },
        "interaction": {"kind": "import_preview_cancel"},
    }

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="modal_driver_deadline_exceeded",
    ) as exc_info:
        signed_gui._perform_qt_action(
            window,
            action,
            import_fixture={
                "import_type": "source_ramp",
                "form_key": "other_ramp",
                "path": str(fixture),
                "size": fixture.stat().st_size,
                "sha256": _sha256(fixture),
            },
        )

    assert "watchdog_expired" in str(exc_info.value)
    assert opened_dialogs
    assert not opened_dialogs[0].isVisible()
    assert not any(
        thread.name == "costflow-signed-gui-modal-watchdog" and thread.is_alive()
        for thread in threading.enumerate()
    )
    window.close()


def test_run_signed_gui_rejects_existing_output_before_process_checks(
    tmp_path: Path,
) -> None:
    output = tmp_path / "receipt.json"
    output.write_text("do not overwrite", encoding="utf-8")

    with pytest.raises(
        signed_gui.SignedGuiAcceptanceError,
        match="output_path_already_exists",
    ):
        signed_gui.run_signed_gui_acceptance(
            plan_path=tmp_path / "missing-plan.json",
            plan_sha256="a" * 64,
            challenge="b" * 64,
            output_path=output,
        )


def test_credential_receipt_contains_reference_not_value(monkeypatch) -> None:
    monkeypatch.setenv("COSTFLOW_SIGNED_GUI_PASSWORD", "highly-sensitive")
    reference = signed_gui.CredentialReference(
        kind="env",
        name="COSTFLOW_SIGNED_GUI_PASSWORD",
    )

    assert signed_gui._resolve_credential(reference, label="password") == "highly-sensitive"
    assert signed_gui._credential_receipt(reference) == {
        "kind": "env",
        "name": "COSTFLOW_SIGNED_GUI_PASSWORD",
    }
    assert "highly-sensitive" not in json.dumps(signed_gui._credential_receipt(reference))


def test_bootstrap_dispatches_only_explicit_signed_gui_mode(monkeypatch) -> None:
    observed: list[list[str]] = []
    monkeypatch.setattr(
        signed_gui,
        "run_cli",
        lambda argv: observed.append(list(argv)) or 17,
    )

    assert dispatch_packaged_mode(["--self-test", "receipt.txt"]) is None
    assert (
        dispatch_packaged_mode(
            [
                "--signed-gui-acceptance",
                "--signed-gui-plan",
                "plan.json",
            ]
        )
        == 17
    )
    assert observed == [
        [
            "--signed-gui-acceptance",
            "--signed-gui-plan",
            "plan.json",
        ]
    ]

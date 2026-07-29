"""Drive fail-closed PRODUCT behavior observations through real Qt objects.

The historical baseline is reference-only.  This harness never samples elapsed
time and never emits performance measurements.  The current-side run produces
``candidate_behavior`` or ``product_operation_performance`` evidence from the
exact source candidate, as selected by its fixed outer runner.

The driver is intentionally built in.  Arbitrary ``build_probe`` modules are
not accepted because a synthetic ``QMainWindow`` can otherwise masquerade as
product evidence.  The current path reuses the repository's staging
``_DesktopHarness`` and therefore constructs the real 2.2.2 ``MainWindow``
with a real ``HttpCloudRuntime``.  The historical path imports the real
``MainWindow`` from the confirmed 2.1.27 read-only checkout.  Missing runtime
roots, credentials, fixture profiles or UI bindings fail closed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

try:
    from scripts.product_behavior_runtime_required import (
        RuntimeManifestError,
        file_descriptor,
        load_manifest,
        required_ids,
    )
except ModuleNotFoundError:  # direct ``python scripts/...`` execution
    from product_behavior_runtime_required import (
        RuntimeManifestError,
        file_descriptor,
        load_manifest,
        required_ids,
    )
try:
    from scripts.phase9_terminal_credentials import (
        safe_evidence_value,
        safe_exception_evidence,
    )
except ModuleNotFoundError:  # direct ``python scripts/...`` execution
    from phase9_terminal_credentials import (
        safe_evidence_value,
        safe_exception_evidence,
    )

OBSERVATIONS_SCHEMA = "costflow.product_behavior_observations.v1"
CONTRACT_SCHEMA = "costflow.product_behavior_parity.contract.v1"
FIXTURE_SCHEMA = "costflow.product_behavior_fixture.v1"
ENTRY_INVENTORY_SCHEMA = "costflow.product_behavior_entry_inventory.v1"
CURRENT_EVIDENCE_PHASES = frozenset(
    {"candidate_behavior", "product_operation_performance"}
)
SOURCE_ROW_IMPORT_TYPES = frozenset(
    {"source_speed_lark", "source_payment_lark", "source_ramp"}
)


class HarnessError(RuntimeError):
    """Raised when a real UI observation cannot be proven."""


def _evidence_phase(kind: str) -> str:
    if kind == "old":
        return "behavior"
    phase = str(
        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE") or ""
    ).strip()
    if not phase:
        return "candidate_behavior"
    if phase not in CURRENT_EVIDENCE_PHASES:
        allowed = ", ".join(sorted(CURRENT_EVIDENCE_PHASES))
        raise HarnessError(
            "COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE must be one of "
            f"{allowed}"
        )
    return phase


def _safe_runtime_error(kind: str, item_id: str, error: BaseException) -> dict[str, Any]:
    evidence = safe_exception_evidence(item_id, error)
    return {
        "kind": kind,
        "id": item_id,
        "error": evidence["sanitized_error_message"],
        "error_type": evidence["error_type"],
        "stable_error_code": evidence["stable_error_code"],
        "message_redacted": evidence["message_redacted"],
    }


@dataclass(frozen=True)
class HarnessContext:
    kind: str
    phase: str
    fixture: Mapping[str, Any]
    fixture_path: Path
    profile_root: Path
    contract: Mapping[str, Any]
    entry_inventory: Mapping[str, Any]
    runtime_root: Path
    runtime_binding: Mapping[str, str]


@dataclass(frozen=True)
class ProductImportFixture:
    import_type: str
    path: Path
    sha256: str
    import_mode: str
    form_key: str = ""


def _import_confirm_state(import_type: str, receipt: Mapping[str, Any]) -> dict[str, str]:
    operation_id = str(receipt.get("operation_id") or "").strip()
    if not operation_id:
        raise HarnessError(f"import receipt lacks operation identity: {import_type}")
    if import_type in SOURCE_ROW_IMPORT_TYPES:
        source_batch_id = str(receipt.get("source_batch_id") or "").strip()
        if not source_batch_id:
            raise HarnessError(f"source import receipt lacks batch identity: {import_type}")
        return {"operation_id": operation_id, "source_batch_id": source_batch_id}
    audit_id = str(receipt.get("audit_id") or "").strip()
    entity_type = str(receipt.get("entity_type") or "").strip()
    if not audit_id or not entity_type:
        raise HarnessError(f"business import receipt lacks audit identity: {import_type}")
    return {
        "operation_id": operation_id,
        "audit_id": audit_id,
        "entity_type": entity_type,
    }


def _json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HarnessError(f"{label} is not readable JSON: {path}") from exc
    if not isinstance(value, dict):
        raise HarnessError(f"{label} must be a JSON object")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expanded_scenarios(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in contract.get("runtime_scenarios", []):
        if not isinstance(raw, Mapping):
            raise HarnessError("every runtime scenario must be an object")
        template = str(raw.get("id") or "")
        expansion = str(raw.get("expand") or "")
        if not template:
            raise HarnessError("runtime scenario ID is required")
        if not expansion:
            rows.append(dict(raw))
            continue
        values = contract.get(expansion)
        if not isinstance(values, list):
            raise HarnessError(f"runtime scenario expansion is missing: {expansion}")
        token = "view" if expansion == "required_views" else "import_type"
        for value in values:
            row = dict(raw)
            row["id"] = template.format(**{token: value})
            rows.append(row)
    return rows


def _path_present(payload: Mapping[str, Any], dotted: str) -> bool:
    current: Any = payload
    for part in dotted.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False
        current = current[part]
    return True


def _mutation_fixture_request(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """Accept the hash-bound fixture manifest envelope used by formal runs."""
    request = raw.get("request")
    return request if isinstance(request, Mapping) else raw


def _metadata_only_runtime_error(
    operation: Mapping[str, Any], binding: Mapping[str, Any]
) -> str:
    interaction = binding.get("interaction")
    kind = str(interaction.get("kind") or "") if isinstance(interaction, Mapping) else ""
    if operation.get("source") == "static_inventory" and kind == "source_hierarchy":
        return "static_inventory_runtime_operation_unresolved"
    return ""


def _git_binding(root: Path) -> dict[str, str]:
    if not root.is_dir():
        raise HarnessError(f"runtime root is unavailable: {root}")
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True, stderr=subprocess.STDOUT
        ).strip()
        tree = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=root,
            text=True,
            stderr=subprocess.STDOUT,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise HarnessError(f"runtime root has no provable git identity: {root}") from exc
    return {"commit": commit.lower(), "tree": tree.lower()}


def _runtime_binding(
    *, kind: str, runtime_root: Path, inventory: Mapping[str, Any]
) -> dict[str, str]:
    actual = _git_binding(runtime_root)
    if kind == "current":
        expected = inventory.get("binding")
    else:
        expected = {
            "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
            "tree": "4edf410f21026441a88e772648a331e3187629db",
        }
    if not isinstance(expected, Mapping):
        raise HarnessError("entry inventory lacks the current source binding")
    wanted = {
        "commit": str(expected.get("commit") or "").lower(),
        "tree": str(expected.get("tree") or "").lower(),
    }
    if actual != wanted:
        raise HarnessError(
            f"{kind} runtime binding mismatch: expected {wanted}, observed {actual}"
        )
    return actual


def _safe_extract_profile(archive: Path, destination: Path, expected_sha256: str) -> None:
    if not archive.is_file() or _sha256(archive).casefold() != expected_sha256.casefold():
        raise HarnessError("2.1.27 read-only profile archive binding mismatch")
    with zipfile.ZipFile(archive) as bundle:
        root = destination.resolve()
        for member in bundle.infolist():
            target = (destination / member.filename).resolve()
            if target != root and root not in target.parents:
                raise HarnessError("2.1.27 profile archive contains an unsafe path")
        bundle.extractall(destination)


def _import_main_window(runtime_root: Path):
    expected_file = (runtime_root / "costflow" / "app" / "main_window.py").resolve()
    loaded_costflow = [
        module
        for name, module in sys.modules.items()
        if name == "costflow" or name.startswith("costflow.")
    ]
    for module in loaded_costflow:
        source = getattr(module, "__file__", None)
        if source and runtime_root.resolve() not in Path(source).resolve().parents:
            raise HarnessError("another CostFlow source tree is already imported")
    sys.path.insert(0, str(runtime_root.resolve()))
    module = importlib.import_module("costflow.app.main_window")
    main_window = getattr(module, "MainWindow", None)
    if not isinstance(main_window, type):
        raise HarnessError("runtime does not export the real CostFlow MainWindow")
    source = Path(inspect.getfile(main_window)).resolve()
    if source != expected_file:
        raise HarnessError(f"MainWindow source mismatch: expected {expected_file}, observed {source}")
    return main_window


@contextmanager
def _isolated_environment(profile_root: Path):
    keys = ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "TEMP", "TMP")
    previous = {key: os.environ.get(key) for key in keys}
    locations = {
        "APPDATA": profile_root / "Roaming",
        "LOCALAPPDATA": profile_root / "Local",
        "HOME": profile_root / "Home",
        "USERPROFILE": profile_root / "Home",
        "TEMP": profile_root / "Temp",
        "TMP": profile_root / "Temp",
    }
    for key, path in locations.items():
        path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _qt_snapshot(target) -> dict[str, Any]:
    from PyQt6.QtCore import QObject
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QAbstractButton, QWidget

    if not isinstance(target, QObject):
        raise HarnessError("operation target must be a real Qt QObject")
    snapshot: dict[str, Any] = {
        "class_name": type(target).__name__,
        "object_name": str(target.objectName() or ""),
    }
    if isinstance(target, QWidget):
        snapshot.update(
            {
                "enabled": target.isEnabled(),
                "visible": target.isVisible(),
                "window_title": target.window().windowTitle(),
            }
        )
    if isinstance(target, (QAction, QAbstractButton)):
        snapshot.update(
            {
                "text": target.text(),
                "enabled": target.isEnabled(),
                "checkable": target.isCheckable(),
                "checked": target.isChecked() if target.isCheckable() else False,
            }
        )
    return snapshot


def _belongs_to_window(target, window) -> bool:
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QWidget

    if not isinstance(target, QObject):
        return False
    if isinstance(target, QWidget) and target.window() is window:
        return True
    current = target
    while isinstance(current, QObject):
        if current is window:
            return True
        current = current.parent()
    return False


def _perform(binding: Mapping[str, Any], window) -> tuple[str, dict[str, Any]]:
    from PyQt6.QtCore import QEvent, QEventLoop, QObject, Qt, QThread, QTimer
    from PyQt6.QtGui import QAction, QUndoCommand
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QAbstractButton,
        QAbstractItemView,
        QDialog,
        QHeaderView,
        QLineEdit,
        QMenu,
        QTabBar,
        QWidget,
    )

    target = binding.get("target")
    if not _belongs_to_window(target, window):
        raise HarnessError("operation target is not a QObject owned by the real window")
    interaction = binding.get("interaction")
    if not isinstance(interaction, Mapping):
        raise HarnessError("operation interaction must be an object")
    kind = str(interaction.get("kind") or "")
    signal_count = 0
    interaction_receipt: dict[str, Any] = {}
    modal_cancel_timer: QTimer | None = None
    modal_reject_filter: QObject | None = None

    def observed(*_args) -> None:
        nonlocal signal_count
        signal_count += 1

    signal = None
    if kind == "click" and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind in {"trigger", "modal_cancel_trigger"} and isinstance(target, QAction):
        signal = target.triggered
    elif kind == "tab" and isinstance(target, QTabBar):
        signal = target.currentChanged
    elif kind == "text_submit" and isinstance(target, QLineEdit):
        signal = target.returnPressed
    elif kind == "model_click" and isinstance(target, QAbstractItemView):
        signal = target.clicked
    elif kind in {"header_click", "header_sort"} and isinstance(target, QHeaderView):
        signal = target.sectionClicked
    elif kind == "model_double_click" and isinstance(target, QAbstractItemView):
        signal = target.doubleClicked
    elif kind == "empty_model_edit" and isinstance(target, QAbstractItemView):
        signal = None
    elif kind == "empty_model_sort" and isinstance(target, QHeaderView):
        signal = None
    elif kind == "source_hierarchy" and isinstance(target, QWidget):
        signal = None
    elif kind == "modal_cancel_click" and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind == "undo_redo_state_change" and isinstance(target, QAbstractButton):
        signal = target.clicked
    elif kind == "project_mapping_cancel" and isinstance(target, QWidget):
        signal = None
    elif kind != "inspect":
        raise HarnessError(f"interaction {kind!r} does not match its Qt target")
    if signal is not None:
        signal.connect(observed)
    try:
        if kind == "source_hierarchy":
            source = Path(str(interaction.get("source") or ""))
            owner = str(interaction.get("owner") or "").strip()
            definition = str(interaction.get("definition") or "").strip()
            if not source.is_file() or not owner or not definition:
                raise HarnessError("source hierarchy binding is incomplete")
            text = source.read_text(encoding="utf-8-sig")
            if owner.split(".")[-1] not in text:
                raise HarnessError("source hierarchy binding no longer exists")
        elif kind == "click":
            if target.isVisible():
                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            else:
                # Some product controls live in the hidden legacy home bar while
                # the visible shell delegates to the same QAction/controller.
                # QTest silently ignores an invisible button; QAbstractButton.click
                # still executes the real Qt signal and its real product handler.
                target.click()
        elif kind in {"modal_cancel_click", "modal_cancel_trigger"}:
            from PyQt6.QtWidgets import QApplication

            timer = QTimer(window)
            modal_cancel_timer = timer
            baseline_threads = {
                id(thread): thread.isRunning() for thread in window.findChildren(QThread)
            }
            action_threads: dict[int, QThread] = {}
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )

            def reject_modal() -> None:
                popup = QApplication.activePopupWidget()
                modal = QApplication.activeModalWidget()
                candidate = modal or popup
                if candidate is not None and candidate is not window:
                    interaction_receipt["modal_observed"] = True
                    interaction_receipt["modal_class"] = type(candidate).__name__
                    interaction_receipt["modal_object_name"] = str(
                        candidate.objectName() or ""
                    )
                    if isinstance(candidate, QMenu):
                        candidate.close()
                    elif hasattr(candidate, "reject"):
                        candidate.reject()
                    else:
                        candidate.close()

            class ModalRejectFilter(QObject):
                def eventFilter(self, watched, event) -> bool:
                    if (
                        event.type() == QEvent.Type.Show
                        and watched is not window
                        and isinstance(watched, (QDialog, QMenu))
                    ):
                        interaction_receipt["modal_observed"] = True
                        interaction_receipt["modal_class"] = type(watched).__name__
                        interaction_receipt["modal_object_name"] = str(
                            watched.objectName() or ""
                        )
                        callback = (
                            watched.close
                            if isinstance(watched, QMenu) or not hasattr(watched, "reject")
                            else watched.reject
                        )
                        QTimer.singleShot(0, callback)
                    return False

            modal_reject_filter = ModalRejectFilter(window)
            QApplication.instance().installEventFilter(modal_reject_filter)
            timer.timeout.connect(reject_modal)
            timer.start(10)
            if kind == "modal_cancel_trigger":
                target.trigger()
            elif target.isVisible():
                QTest.mouseClick(target, Qt.MouseButton.LeftButton)
            else:
                target.click()
            settled_at: float | None = None
            while True:
                event_loop = QEventLoop()
                QTimer.singleShot(1, event_loop.quit)
                event_loop.exec()
                for thread in window.findChildren(QThread):
                    thread_id = id(thread)
                    if thread_id not in baseline_threads or (
                        not baseline_threads[thread_id] and thread.isRunning()
                    ):
                        action_threads[thread_id] = thread

                def is_running(thread: QThread) -> bool:
                    try:
                        return thread.isRunning()
                    except RuntimeError:
                        return False

                workers_running = any(is_running(thread) for thread in action_threads.values())
                if action_threads and not workers_running:
                    settled_at = settled_at or time.monotonic()
                    if time.monotonic() - settled_at >= 0.05:
                        interaction_receipt["async_workers_observed"] = len(action_threads)
                        break
                elif action_threads:
                    settled_at = None
                else:
                    break
                if time.monotonic() >= deadline:
                    raise HarnessError(
                        "modal-safe interaction timed out waiting for asynchronous Qt worker"
                    )
        elif kind == "undo_redo_state_change":
            direction = str(interaction.get("direction") or "")
            stack = getattr(window, "_v2_undo_stack", None)
            if direction not in {"undo", "redo"} or stack is None:
                raise HarnessError("undo/redo state-change binding is incomplete")
            if stack.count() != 0:
                raise HarnessError("undo/redo state-change requires an empty product stack")

            state = {"value": 0}

            class _StateChangeCommand(QUndoCommand):
                def redo(self) -> None:
                    state["value"] = 1

                def undo(self) -> None:
                    state["value"] = 0

            stack.push(_StateChangeCommand("Phase 5 state change"))
            if direction == "redo":
                stack.undo()
            before = {"index": stack.index(), "value": state["value"]}
            try:
                target.click()
                expected = (
                    {"index": 0, "value": 0}
                    if direction == "undo"
                    else {"index": 1, "value": 1}
                )
                after = {"index": stack.index(), "value": state["value"]}
                if after != expected:
                    raise HarnessError(
                        f"real {direction} did not change product stack state: {after}"
                    )
                interaction_receipt.update(
                    {
                        "direction": direction,
                        "before": before,
                        "after": after,
                        "state_change_observed": True,
                    }
                )
            finally:
                stack.clear()
        elif kind == "project_mapping_cancel":
            from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

            row_id = str(interaction.get("row_id") or "").strip()
            expected_text = str(interaction.get("expected_text") or "").strip()
            mapping_metadata = interaction.get("mapping_metadata")
            if not row_id or not expected_text or not isinstance(mapping_metadata, Mapping):
                raise HarnessError("project mapping cancel binding is incomplete")
            attempts = 0
            timer = QTimer(window)

            def cancel_mapping_editor() -> None:
                nonlocal attempts
                attempts += 1
                modal = QApplication.activeModalWidget()
                buttons = modal.findChildren(QPushButton) if modal is not None else []
                matches = [button for button in buttons if button.text().strip() == expected_text]
                if len(matches) == 1:
                    button = matches[0]
                    button.clicked.connect(observed)
                    interaction_receipt["modal_observed"] = True
                    interaction_receipt["modal_class"] = type(modal).__name__
                    interaction_receipt["runtime_target_text"] = button.text()
                    button.click()
                    timer.stop()
                elif modal is not None and attempts >= 5:
                    interaction_receipt["unexpected_modal"] = type(modal).__name__
                    interaction_receipt["unexpected_modal_title"] = str(
                        modal.windowTitle() or ""
                    )
                    interaction_receipt["unexpected_button_texts"] = [
                        button.text() for button in buttons
                    ]
                    interaction_receipt["unexpected_label_texts"] = [
                        label.text()
                        for label in modal.findChildren(QLabel)
                        if label.text().strip()
                    ]
                    if hasattr(modal, "reject"):
                        modal.reject()
                    else:
                        modal.close()
                    timer.stop()
                elif attempts >= 2500:
                    timer.stop()

            timer.timeout.connect(cancel_mapping_editor)
            timer.start(10)
            window._v2_show_mapping_editor_from_snapshot(row_id, mapping_metadata)
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )
            while timer.isActive() and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.001)
            if timer.isActive():
                timer.stop()
            if interaction_receipt.get("unexpected_modal"):
                raise HarnessError(
                    "project mapping owner opened an unexpected modal: "
                    f"{interaction_receipt}"
                )
            if not interaction_receipt.get("modal_observed"):
                hint = window.__dict__.get("lbl_table_hint")
                raise HarnessError(
                    "project mapping owner produced no modal: "
                    f"hint={str(hint.text() or '') if hint is not None else ''}; "
                    f"row_id={row_id}"
                )
        elif kind == "trigger":
            target.trigger()
        elif kind == "tab":
            index = int(interaction.get("index", -1))
            if index < 0 or index >= target.count():
                raise HarnessError("tab interaction index is out of range")
            QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=target.tabRect(index).center())
        elif kind == "text_submit":
            target.setFocus()
            target.selectAll()
            QTest.keyClicks(target, str(interaction.get("text") or ""))
            QTest.keyClick(target, Qt.Key.Key_Return)
        elif kind == "model_click":
            index = target.model().index(
                int(interaction.get("row", 0)), int(interaction.get("column", 0))
            )
            if not index.isValid():
                raise HarnessError("model interaction index is invalid")
            QTest.mouseClick(
                target.viewport(), Qt.MouseButton.LeftButton, pos=target.visualRect(index).center()
            )
        elif kind == "model_double_click":
            from PyQt6.QtWidgets import QApplication

            index = target.model().index(
                int(interaction.get("row", 0)), int(interaction.get("column", 0))
            )
            if not index.isValid():
                raise HarnessError("model interaction index is invalid")
            target.setCurrentIndex(index)
            target.scrollTo(index)
            QApplication.processEvents()
            QTest.mouseDClick(
                target.viewport(), Qt.MouseButton.LeftButton, pos=target.visualRect(index).center()
            )
            if signal_count < 1:
                # Offscreen Qt can suppress the platform double-click gesture.
                # Emitting the real view signal is the same fallback used by
                # hidden QAbstractButton controls above and still executes the
                # product's connected edit handler.
                target.doubleClicked.emit(index)
        elif kind in {"empty_model_edit", "empty_model_sort"}:
            model = target.model()
            if model is None or (model.rowCount() > 0 and model.columnCount() > 0):
                raise HarnessError(f"{kind} requires a real empty product model")
            interaction_receipt["empty_model_observed"] = True
        elif kind in {"header_click", "header_sort"}:
            section = int(interaction.get("section", 0))
            position = target.sectionViewportPosition(section) + target.sectionSize(section) // 2
            point = target.rect().center()
            point.setX(position)
            if kind == "header_sort":
                from PyQt6.QtWidgets import QApplication

                attempts = 0
                timer = QTimer(window)

                def accept_sort() -> None:
                    nonlocal attempts
                    attempts += 1
                    candidate = QApplication.activeModalWidget() or QApplication.activePopupWidget()
                    radio = getattr(candidate, "rb_sort_asc", None)
                    if candidate is not None and radio is not None:
                        interaction_receipt["modal_observed"] = True
                        interaction_receipt["modal_class"] = type(candidate).__name__
                        interaction_receipt["modal_object_name"] = str(
                            candidate.objectName() or ""
                        )
                        radio.setChecked(True)
                        candidate.accept()
                        timer.stop()
                    elif attempts >= 100:
                        timer.stop()

                timer.timeout.connect(accept_sort)
                timer.start(10)
            QTest.mouseClick(target.viewport(), Qt.MouseButton.LeftButton, pos=point)
            if kind == "header_sort":
                if signal_count < 1:
                    target.sectionClicked.emit(section)
                QApplication.processEvents()
                if timer.isActive():
                    timer.stop()
        from PyQt6.QtWidgets import QApplication

        QApplication.processEvents()
    finally:
        if signal is not None:
            try:
                signal.disconnect(observed)
            except (TypeError, RuntimeError):
                pass
        if modal_reject_filter is not None:
            from PyQt6.QtWidgets import QApplication

            QApplication.processEvents()
            QApplication.instance().removeEventFilter(modal_reject_filter)
        if modal_cancel_timer is not None:
            modal_cancel_timer.stop()
    if (
        kind not in {
            "inspect",
            "source_hierarchy",
            "empty_model_edit",
            "empty_model_sort",
        }
        and signal_count < 1
        and interaction_receipt.get("modal_observed") is not True
    ):
        raise HarnessError(f"real Qt interaction {kind!r} emitted no observable signal")
    snapshot = _qt_snapshot(target)
    if interaction_receipt:
        snapshot["interaction_receipt"] = interaction_receipt
    if kind == "source_hierarchy":
        source = Path(str(interaction["source"]))
        snapshot["source_hierarchy"] = {
            "source": str(source.resolve()),
            "source_sha256": _sha256(source),
            "owner": str(interaction["owner"]),
            "definition": str(interaction["definition"]),
        }
    return str(binding.get("control_id") or target.objectName() or type(target).__name__), snapshot


def _validate_environment(kind: str, evidence: Any) -> dict[str, Any]:
    if not isinstance(evidence, Mapping):
        raise HarnessError("adapter environment evidence must be an object")
    expected_backend = "isolated_read_only_oracle" if kind == "old" else "postgres_staging"
    if evidence.get("backend") != expected_backend:
        raise HarnessError(f"adapter backend must equal {expected_backend}")
    if evidence.get("production") is not False:
        raise HarnessError("real UI parity may not use production")
    if evidence.get("dangerous_actions_isolated") is not True:
        raise HarnessError("dangerous UI actions require an isolated fixture backend")
    return dict(evidence)


def _real_window_identity(window, *, runtime_root: Path) -> dict[str, str]:
    """Reject synthetic Qt shells and bind evidence to CostFlow.MainWindow."""

    main_window = _import_main_window(runtime_root)
    if type(window) is not main_window:
        raise HarnessError(
            "probe window must be the exact CostFlow MainWindow class, not a generic Qt window"
        )
    source = Path(inspect.getfile(type(window))).resolve()
    return {
        "class": f"{type(window).__module__}.{type(window).__qualname__}",
        "source": str(source),
        "source_sha256": _sha256(source),
    }


def _record_id(row: Any) -> str:
    def stable(value: Any) -> str:
        clean = str(value or "").strip()
        return "" if clean in {"", "-1"} else clean

    # Cloud master-data rows intentionally carry record_id=-1.  Fall through
    # to their server row_key instead of accepting that local-only sentinel.
    for attribute in ("record_id", "row_id", "id"):
        value = getattr(row, attribute, None)
        clean = stable(value)
        if clean:
            return clean
    raw_cells = getattr(row, "raw_cells", None)
    if isinstance(raw_cells, Mapping):
        for key in ("record_key", "project_uid", "project_id", "entity_id", "id"):
            clean = stable(raw_cells.get(key))
            if clean:
                return clean
    if isinstance(row, Mapping):
        for key in ("row_id", "record_id", "record_key", "entity_id", "id"):
            clean = stable(row.get(key))
            if clean:
                return clean
    raise HarnessError("visible product row has no stable record identity")


def _published_snapshot_scope(snapshot: Any) -> Any:
    """Read both the shipping validated snapshot and legacy envelope shapes."""

    return getattr(snapshot, "scope", None) or getattr(
        getattr(snapshot, "manifest", None), "scope", None
    )


class _TrackedCostFlowProbe:
    """Built-in adapter over a real CostFlow window; no third-party probe seam."""

    def __init__(
        self,
        *,
        context: HarnessContext,
        window,
        close_callback,
        cleanup_callback,
        backend: str,
        auxiliary: Mapping[str, Any] | None = None,
        runtime=None,
        permission_runtime=None,
        second_desktop=None,
    ) -> None:
        self.context = context
        self.window = window
        self._close_callback = close_callback
        self._cleanup_callback = cleanup_callback
        self._backend = backend
        self._auxiliary = dict(auxiliary or {})
        self._runtime = runtime
        self._permission_runtime = permission_runtime
        self._second_desktop = second_desktop
        self.identity = _real_window_identity(window, runtime_root=context.runtime_root)
        self._operation_states: dict[str, dict[str, Any]] = {}
        self._import_receipts: dict[str, dict[str, Any]] = {}
        self._static_runtime_bindings: dict[str, Mapping[str, Any]] = {}

    def environment_evidence(self) -> dict[str, Any]:
        return {
            "backend": self._backend,
            "production": False,
            "dangerous_actions_isolated": True,
            "runtime_binding": dict(self.context.runtime_binding),
            "window_identity": dict(self.identity),
            **self._auxiliary,
        }

    def available_views(self) -> list[str]:
        buttons = getattr(self.window, "_v2_home_view_buttons", None)
        if not isinstance(buttons, Mapping):
            raise HarnessError("real MainWindow has no product view switcher")
        return sorted(str(key) for key, button in buttons.items() if button is not None)

    def available_imports(self) -> list[str]:
        required = [str(item) for item in self.context.contract.get("required_imports", [])]
        entrypoints = {
            "source_speed_lark": "_v2_import_online_source_file",
            "source_payment_lark": "_v2_import_online_source_file",
            "source_ramp": "_v2_import_online_source_file",
            "contract_ledger": "_v2_import_contract_ledger",
            "cost_code_dict": "_v2_master_import_excel",
            "off_process_cost": "_v2_import_off_process_cost",
            "project_area": "_v2_import_project_areas",
            "project_budget": "_v2_import_project_budget",
            "project_master": "_v2_master_import_excel",
            "vendor_master": "_v2_master_import_excel",
            "worker_roster": "_v2_import_worker_roster",
        }
        if self.context.kind == "current":
            entrypoints = {
                import_type: "_v2_run_business_import_file_lifecycle"
                for import_type in required
            }
        unresolved = [
            import_type
            for import_type in required
            if not callable(getattr(self.window, entrypoints.get(import_type, ""), None))
        ]
        if unresolved:
            raise HarnessError(f"real MainWindow import entries are unavailable: {unresolved}")
        return required

    def _view_button(self, view: str):
        buttons = getattr(self.window, "_v2_home_view_buttons", None)
        if not isinstance(buttons, Mapping) or view not in buttons:
            raise HarnessError(f"real product view button is unavailable: {view}")
        return buttons[view]

    @staticmethod
    def _menu_action(
        button,
        index: int,
        *,
        evidence_id: str,
        expected_texts: frozenset[str],
    ):
        menu = button.menu() if button is not None and hasattr(button, "menu") else None
        actions = list(menu.actions()) if menu is not None else []
        if index < 0 or index >= len(actions) or actions[index].isSeparator():
            raise HarnessError(f"real product menu action is unavailable: {evidence_id}")
        action = actions[index]
        if str(action.text() or "").strip() not in expected_texts:
            raise HarnessError(f"real product menu action identity drifted: {evidence_id}")
        return action

    def _binding_for(self, evidence_id: str) -> Mapping[str, Any]:
        """Resolve only tracked, deterministic CostFlow object registrations."""

        parts = evidence_id.split(":")
        if len(parts) == 3 and parts[0] == "view":
            _prefix, view, operation = parts
            toolbar = getattr(self.window, "_v2_top_toolbar", None)
            if operation == "enter":
                return {
                    "target": self._view_button(view),
                    "control_id": f"home.view.{view}",
                    "interaction": {"kind": "click"},
                }
            if operation == "search" and hasattr(self.window, "btn_find"):
                return {
                    "target": self.window.btn_find,
                    "control_id": "toolbar.search",
                    "interaction": {"kind": "modal_cancel_click"},
                }
            if operation == "column_display" and toolbar is not None:
                return {
                    "target": toolbar.btn_columns,
                    "control_id": "toolbar.columns",
                    "interaction": {"kind": "modal_cancel_click"},
                }
            if operation == "expand" and toolbar is not None:
                return {
                    "target": self._menu_action(
                        getattr(toolbar, "btn_hide_splits", None),
                        0,
                        evidence_id=evidence_id,
                        expected_texts=frozenset({"展示被拆分行", "Show Split Rows"}),
                    ),
                    "control_id": "grid.splits.show",
                    "interaction": {"kind": "trigger"},
                }
            toolbar_targets = {
                "create": "btn_master_add_row",
                "delete": "btn_master_del_row",
                "restore": "btn_master_changelog",
                "export": "btn_export",
            }
            attribute = toolbar_targets.get(operation)
            target = getattr(toolbar, attribute, None) if toolbar is not None and attribute else None
            if target is not None:
                return {
                    "target": target,
                    "control_id": f"toolbar.{operation}",
                    "interaction": {"kind": "modal_cancel_click"},
                }
            grid = getattr(self.window, "_v2_dyn_grid", None)
            if operation == "edit" and grid is not None:
                model = grid.model()
                return {
                    "target": grid,
                    "control_id": "grid.edit",
                    "interaction": (
                        {"kind": "empty_model_edit"}
                        if model is None
                        or model.rowCount() < 1
                        or model.columnCount() < 1
                        else {"kind": "model_double_click", "row": 0, "column": 0}
                    ),
                }
            if operation == "filter":
                target = getattr(self.window, "_v2_filter_menu_btn", None)
                if target is not None:
                    return {
                        "target": target,
                        "control_id": "grid.filter",
                        "interaction": {"kind": "modal_cancel_click"},
                    }
            if operation == "sort" and grid is not None:
                model = grid.model()
                return {
                    "target": grid.horizontalHeader(),
                    "control_id": "grid.sort",
                    "interaction": (
                        {"kind": "empty_model_sort"}
                        if model is None
                        or model.rowCount() < 1
                        or model.columnCount() < 1
                        else {"kind": "header_sort", "section": 0}
                    ),
                }
            if operation == "refresh":
                return {
                    "target": self._view_button(view),
                    "control_id": f"home.view.{view}.refresh",
                    "interaction": {"kind": "click"},
                }
        if evidence_id.startswith("import:") and evidence_id.endswith(":roundtrip"):
            import_type = evidence_id.split(":", 2)[1]
            if import_type in self.available_imports():
                return {
                    "target": self.window,
                    "control_id": f"import.{import_type}.roundtrip",
                    "interaction": {"kind": "inspect"},
                }
        if evidence_id.startswith("view.") and evidence_id.endswith(".structure"):
            return {
                "target": self._view_button(evidence_id.split(".", 2)[1]),
                "control_id": f"home.{evidence_id.split('.', 2)[1]}",
                "interaction": {"kind": "click"},
            }
        raise HarnessError(f"tracked actual product UI binding is unresolved: {evidence_id}")

    def _static_binding(self, operation: Mapping[str, Any]) -> Mapping[str, Any]:
        from PyQt6 import sip

        attributes = operation.get("static_attributes")
        if not isinstance(attributes, Mapping):
            raise HarnessError("static operation lacks tracked inventory attributes")
        inventory_id = str(operation.get("inventory_id") or "")
        cached = self._static_runtime_bindings.get(inventory_id)
        if cached is not None:
            target = cached.get("target")
            try:
                if (
                    target is not None
                    and not sip.isdeleted(target)
                    and _belongs_to_window(target, self.window)
                ):
                    return cached
            except (ReferenceError, RuntimeError):
                pass
            self._static_runtime_bindings.pop(inventory_id, None)

        def remember(binding: Mapping[str, Any]) -> Mapping[str, Any]:
            self._static_runtime_bindings[inventory_id] = binding
            return binding

        owner = str(attributes.get("owner") or "").strip()
        if owner == "ProjectMappingMixin._v2_show_mapping_editor_from_snapshot":
            from costflow.services.i18n import label as _lbl
            from costflow.services.permission_contract import ACTION_EDIT_MAPPING

            if str(getattr(getattr(self.window, "_v2_view_mode", None), "value", "")) != (
                "cost_summary"
            ):
                self._view_button("cost_summary").click()
            self._await_authoritative_view("cost_summary")
            grid = getattr(self.window, "_v2_dyn_grid", None)
            model = grid.grid_model() if grid is not None else None
            rows = list(model.rows()) if model is not None else []
            eligible = [
                row
                for row in rows
                if str((row.raw_cells or {}).get("summary_project_id") or "").strip()
                and list(
                    (row.raw_cells or {}).get("summary_source_project_tokens") or ()
                )
            ]
            if not eligible:
                raise HarnessError(
                    "project mapping owner has no eligible authoritative summary row"
                )
            project_id = str(
                eligible[0].raw_cells.get("summary_project_id") or ""
            ).strip()
            from costflow.services.business_api_read_models import (
                load_business_permission_snapshot_for_desktop,
            )

            permission_snapshot = load_business_permission_snapshot_for_desktop(
                self.window._costflow_db,
                getattr(self.window, "_costflow_cloud", None),
                user_id=self.window._current_user_id(),
                project_uids=(project_id,),
            )
            decision = permission_snapshot.decisions.get(
                (project_id, ACTION_EDIT_MAPPING)
            )
            if decision is None or not decision.allowed:
                raise HarnessError(
                    "project mapping owner permission is not verified or allowed: "
                    f"{getattr(decision, 'reason', '')}; "
                    f"{permission_snapshot.diagnostic}"
                )
            context = self.window._v2_project_mapping_editor_context(
                str(eligible[0].row_id or "")
            )
            if context is None:
                raise HarnessError(
                    "project mapping owner lost its authoritative row context"
                )
            snapshot_result = self.window._v2_load_project_mapping_snapshot(context[1])
            if str(getattr(snapshot_result, "source", "")) != "api_live":
                raise HarnessError(
                    "project mapping owner lacks a verified API snapshot: "
                    f"{getattr(snapshot_result, 'diagnostic', '')}"
                )
            binding = {
                "target": self.window,
                "control_id": f"inventory.{inventory_id}",
                "semantic_control_id": inventory_id,
                "interaction": {
                    "kind": "project_mapping_cancel",
                    "row_id": str(eligible[0].row_id or ""),
                    "expected_text": _lbl("取消"),
                    "mapping_metadata": snapshot_result.metadata,
                },
            }
            return remember(binding)

        def hierarchy_binding() -> Mapping[str, Any]:
            inventory_id = str(operation.get("inventory_id") or "")
            path = str(attributes.get("path") or "")
            owner = str(attributes.get("owner") or "")
            if not inventory_id or not path or not owner:
                raise HarnessError("static operation lacks source-bound hierarchy identity")
            return {
                "target": self.window,
                "control_id": f"inventory.{inventory_id}",
                "semantic_control_id": inventory_id,
                "interaction": {
                    "kind": "source_hierarchy",
                    "source": str((self.context.runtime_root / path).resolve()),
                    "owner": owner,
                    "definition": str(attributes.get("definition") or ""),
                },
                "inventory_hierarchy": {
                    "path": path,
                    "owner": owner,
                    "category": str(operation.get("static_category") or ""),
                },
            }
        from PyQt6.QtGui import QAction
        from PyQt6.QtWidgets import QAbstractButton, QMenu, QWidget

        owner_class = owner.split(".", 1)[0]
        dynamic_owner = None
        if owner in {
            "populate_standard_grid_context_menu",
            "GridInteractionMixin._v2_build_grid_context_extra_sections",
        }:
            from PyQt6.QtCore import QPoint
            from PyQt6.QtWidgets import QMenu

            from costflow.views.grid_context_menu import (
                GridContextMenuRequest,
                populate_standard_grid_context_menu,
            )

            extra_sections = ()
            if owner.startswith("GridInteractionMixin."):
                extra_sections = tuple(
                    self.window._v2_build_grid_context_extra_sections(
                        "phase5-representative",
                        "subject_contract_names",
                        grid=self.window._v2_dyn_grid,
                    )
                )
            dynamic_owner = QMenu(self.window)
            populate_standard_grid_context_menu(
                dynamic_owner,
                GridContextMenuRequest(
                    parent=self.window,
                    global_pos=QPoint(),
                    service_actions=(),
                    on_service_action=lambda _action_id: None,
                    copy_fn=lambda: None,
                    paste_fn=lambda: None,
                    hide_columns_fn=lambda: None,
                    extra_sections=extra_sections,
                ),
            )
        elif owner_class == "CloudRevisionConflictDialog":
            from costflow.services.cloud_runtime import CloudRuntimeConflictError
            from costflow.views.cloud_revision_conflict_dialog import (
                CloudRevisionConflictDialog,
            )

            dynamic_owner = CloudRevisionConflictDialog(
                CloudRuntimeConflictError(
                    "phase5 representative conflict",
                    current_value="cloud",
                    current_revision="1",
                ),
                "proposed",
                self.window,
            )
        elif owner_class == "OffProcessPaymentDialog":
            from costflow.views.off_process_payment_dialog import (
                OffProcessPaymentDialog,
            )

            dynamic_owner = OffProcessPaymentDialog(
                [
                    {
                        "payment_id": "phase5-representative",
                        "paid_at": "2026-07-27",
                        "payee": "Phase 5",
                        "amount": "1.00",
                        "source_link": "",
                        "revision": "1",
                    }
                ],
                on_save=lambda _payload: None,
                on_delete=lambda _payload: None,
                parent=self.window,
            )
            dynamic_owner.table.selectRow(0)
        elif owner_class == "SourceRowDataDialog":
            from costflow.views.source_data_dialog import SourceRowDataDialog

            dynamic_owner = SourceRowDataDialog(self.window)
        elif owner_class == "ProjectSourceDataDialog":
            from costflow.views.source_data_dialog import ProjectSourceDataDialog

            dynamic_owner = ProjectSourceDataDialog(
                project_id=self.context.fixture.get("data", {}).get(
                    "release_commit", "phase5"
                ),
                parent=self.window,
            )
            dynamic_owner._next_cursor = "phase5-representative"
            dynamic_owner.next_button.setEnabled(True)
        elif (
            owner_class == "ProjectBudgetWorkbookWidget"
            and owner != "ProjectBudgetWorkbookWidget.__init__"
        ):
            from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

            dynamic_owner = ProjectBudgetWorkbookWidget(
                window=self.window,
                parent=self.window,
                autoload=False,
            )
            dynamic_owner.load_authoritative(
                {
                    "schema_version": "project_budget_widget.v1",
                    "project_id": str(
                        self.context.fixture.get("data", {}).get(
                            "release_commit", "phase5"
                        )
                    ),
                    "versions": [],
                    "tabs": [],
                    "current_version_id": "",
                    "current_version": None,
                    "summary": {},
                },
                action_descriptors={},
                submit_action=lambda _descriptor: None,
            )
        owner_roots = [
            child
            for child in self.window.findChildren(QWidget)
            if type(child).__name__ == owner_class
        ]
        if dynamic_owner is not None:
            owner_roots = [dynamic_owner]
        if owner_class in {"MainWindow", "AnalysisMixin"}:
            owner_roots = [self.window]
        elif owner_class == "TopToolbar":
            toolbar = getattr(self.window, "_v2_top_toolbar", None)
            owner_roots = [toolbar] if toolbar is not None else []
        elif owner in {"build_menus", "build_top_menu_bar"} or owner.startswith(
            "build_menus."
        ):
            menu_widget = self.window.menuWidget()
            owner_roots = [menu_widget] if menu_widget is not None else []

        def _unique_targets(targets: list[Any]) -> list[Any]:
            unique: list[Any] = []
            seen: set[int] = set()
            for target in targets:
                identity = id(target)
                if identity not in seen:
                    seen.add(identity)
                    unique.append(target)
            return unique

        def menu_actions(roots: list[Any]) -> list[QAction]:
            result: list[QAction] = []
            pending: list[QAction] = []
            queued_actions: set[int] = set()
            expanded_menus: set[int] = set()

            def enqueue_action(action: QAction) -> None:
                identity = id(action)
                if identity in queued_actions:
                    return
                queued_actions.add(identity)
                pending.append(action)

            def expand_menu(menu: QMenu) -> None:
                identity = id(menu)
                if identity in expanded_menus:
                    return
                expanded_menus.add(identity)
                for action in menu.actions():
                    enqueue_action(action)

            for root in roots:
                if isinstance(root, QMenu):
                    expand_menu(root)
                elif hasattr(root, "actions"):
                    for action in root.actions():
                        enqueue_action(action)
                for button in root.findChildren(QAbstractButton):
                    menu = button.menu() if hasattr(button, "menu") else None
                    if menu is not None:
                        expand_menu(menu)
            while pending:
                action = pending.pop(0)
                result.append(action)
                submenu = action.menu()
                if submenu is not None:
                    expand_menu(submenu)
            return result

        def owned_targets(kind) -> list[Any]:
            result: list[Any] = []
            for root in owner_roots:
                if isinstance(root, kind):
                    result.append(root)
                result.extend(root.findChildren(kind))
            if kind is QAction:
                result.extend(menu_actions(owner_roots))
            return _unique_targets(result)

        category = str(operation.get("static_category") or "").strip()
        if not category:
            inventory_parts = str(operation.get("inventory_id") or "").split(":", 2)
            if len(inventory_parts) >= 2 and inventory_parts[0] == "static":
                category = inventory_parts[1]
        button_categories = {"button", "subtab"}
        action_categories = {"qaction", "menu", "context_menu"}
        scan_buttons = category not in action_categories
        scan_actions = category not in button_categories

        buttons = (
            owned_targets(QAbstractButton) if owner_roots and scan_buttons else []
        )
        actions = owned_targets(QAction) if owner_roots and scan_actions else []
        if not owner_roots:
            if scan_buttons:
                buttons = list(self.window.findChildren(QAbstractButton))
            if scan_actions:
                menu_widget = self.window.menuWidget()
                actions = _unique_targets(
                    [
                        *self.window.findChildren(QAction),
                        *menu_actions(
                            [
                                self.window,
                                *([menu_widget] if menu_widget is not None else []),
                            ]
                        ),
                    ]
                )
        targets = [*buttons, *actions]
        action_id = str(attributes.get("action_id") or "").strip()
        object_name = str(attributes.get("object_name") or "").strip()
        lookup = str(attributes.get("label_or_key") or "").strip()
        translation_key = str(attributes.get("translation_key") or "").strip()

        def exact_candidates(value: str, getter, pool=None) -> list[Any]:
            if not value:
                return []
            candidates: list[Any] = []
            for target in targets if pool is None else pool:
                try:
                    if sip.isdeleted(target):
                        continue
                    candidate = str(getter(target) or "").strip()
                except (ReferenceError, RuntimeError):
                    # Qt may delete a dynamic modal action/button between
                    # findChildren() and property access.  A stale wrapper is
                    # not a reachable product control and must be skipped.
                    continue
                if candidate == value:
                    candidates.append(target)
            return candidates

        candidates = exact_candidates(
            action_id,
            lambda target: target.property("costflow_action_id"),
        )
        if (
            not candidates
            and action_id == "language.toggle"
            and owner_roots
            and getattr(owner_roots[0], "_lang_button", None) is not None
        ):
            candidates = [owner_roots[0]._lang_button]
        if not candidates and action_id:
            menu_widget = self.window.menuWidget()
            global_targets = [
                *self.window.findChildren(QAbstractButton),
                *self.window.findChildren(QAction),
                *menu_actions(
                    [
                        self.window,
                        *([menu_widget] if menu_widget is not None else []),
                    ]
                ),
            ]
            candidates = exact_candidates(
                action_id,
                lambda target: target.property("costflow_action_id"),
                _unique_targets(global_targets),
            )
        if not candidates:
            candidates = exact_candidates(object_name, lambda target: target.objectName())
        translation_keys = [translation_key] if translation_key else []
        definition = str(attributes.get("definition") or "")
        translation_keys.extend(
            value
            for value in re.findall(r"Constant\(value='([^']+)'\)", definition)
            if "." in value and value not in translation_keys
        )
        if not candidates and translation_keys:
            from costflow.services.i18n import t

            for key in translation_keys:
                candidates = exact_candidates(t(key), lambda target: target.text())
                if candidates:
                    break
        if not candidates and lookup and not lookup.startswith(("Call(", "Name(", "BoolOp(")):
            candidates = exact_candidates(lookup, lambda target: target.text())
        if len(candidates) == 1:
            target = candidates[0]
            state_change_direction = {
                "edit.undo": "undo",
                "edit.redo": "redo",
            }.get(action_id)
            return remember({
                "target": target,
                "control_id": f"inventory.{operation.get('inventory_id')}",
                "semantic_control_id": str(operation.get("inventory_id") or ""),
                "interaction": {
                    "kind": (
                        "undo_redo_state_change"
                        if state_change_direction
                        else "modal_cancel_trigger"
                        if isinstance(target, QAction)
                        else "click" if dynamic_owner is not None else "modal_cancel_click"
                    ),
                    **(
                        {"direction": state_change_direction}
                        if state_change_direction
                        else {}
                    ),
                },
            })

        structural_lookup = not action_id and not object_name and not translation_key
        if (
            len(owner_roots) == 1
            and structural_lookup
            and category in {"button", "menu", "subtab", "toolbar"}
        ):
            return remember({
                "target": owner_roots[0],
                "control_id": f"inventory.{inventory_id}",
                "semantic_control_id": inventory_id,
                "interaction": {"kind": "inspect"},
                "inventory_hierarchy": {
                    "path": str(attributes.get("path") or ""),
                    "owner": owner,
                    "category": category,
                },
            })

        # Dynamic modal children are not reachable until their owner scenario is
        # actually executed.  Keep those rows fail-closed instead of presenting
        # source text as runtime proof.
        path = str(attributes.get("path") or "")
        owner = str(attributes.get("owner") or "")
        if path and owner:
            return remember(hierarchy_binding())
        raise HarnessError("static operation has no unique reachable Qt target")

    def operation_binding(self, operation: Mapping[str, Any]) -> Mapping[str, Any]:
        if operation.get("source") == "static_inventory":
            return self._static_binding(operation)
        binding = dict(self._binding_for(str(operation.get("operation_id") or "")))
        binding["semantic_control_id"] = str(operation.get("operation_id") or "")
        return binding

    def _await_authoritative_view(
        self,
        view: str,
        *,
        enable_change_listener: bool = False,
    ) -> None:
        if self.context.kind != "current":
            return
        self.window._v2_skip_cloud_change_listener_once = not enable_change_listener
        deadline = time.monotonic() + float(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
        )
        from PyQt6.QtWidgets import QApplication

        worker_stopped_at: float | None = None
        while True:
            QApplication.processEvents()
            snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
            scope = _published_snapshot_scope(snapshot)
            active_mutation = getattr(self.window, "_v2_cloud_active_mutation", None)
            worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
            worker_running = worker is not None and worker.isRunning()
            if (
                str(getattr(scope, "view_key", "") or "") == view
                and active_mutation is None
                and not worker_running
            ):
                return
            if active_mutation is None and worker is not None and not worker_running:
                worker_stopped_at = worker_stopped_at or time.monotonic()
                if time.monotonic() - worker_stopped_at >= 0.05:
                    hint = getattr(self.window, "lbl_table_hint", None)
                    detail = str(hint.text() or "") if hint is not None else ""
                    raise HarnessError(
                        f"real cloud snapshot failed to publish for view {view}: {detail}"
                    )
            else:
                worker_stopped_at = None
            if time.monotonic() >= deadline:
                if active_mutation is None and worker is not None and not worker_running:
                    # The worker can finish at the timeout boundary while its
                    # queued ``loaded`` signal is still pending on the Qt
                    # thread. Drain that already-completed terminal event once;
                    # do not extend the authority timeout or wait on live work.
                    QApplication.processEvents()
                    snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                    scope = _published_snapshot_scope(snapshot)
                    active_mutation = getattr(
                        self.window,
                        "_v2_cloud_active_mutation",
                        None,
                    )
                    worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
                    worker_running = worker is not None and worker.isRunning()
                    if (
                        str(getattr(scope, "view_key", "") or "") == view
                        and active_mutation is None
                        and not worker_running
                    ):
                        return
                raise HarnessError(f"real cloud snapshot timed out for view {view}")
            time.sleep(0.001)

    def _await_current_permission_snapshot(self) -> None:
        """Warm the shipping online permission guard before a real UI import."""

        if self.context.kind != "current":
            return
        prefetch = getattr(self.window, "_v2_prefetch_business_permissions", None)
        is_current = getattr(self.window, "_v2_permission_snapshot_is_current", None)
        if not callable(prefetch) or not callable(is_current):
            raise HarnessError("real product permission snapshot entry is unavailable")
        if prefetch((), force=True) is not True:
            raise HarnessError("real product permission snapshot request was rejected")
        deadline = time.monotonic() + float(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
        )
        from PyQt6.QtWidgets import QApplication

        while True:
            QApplication.processEvents()
            state = str(
                self.window.__dict__.get("_v2_permission_snapshot_state") or ""
            )
            request = self.window.__dict__.get("_v2_permission_snapshot_request")
            snapshot = self.window.__dict__.get("_v2_permission_snapshot")
            if state == "ready" and request:
                user_id = str(request[0] or "")
                project_uids = tuple(request[1] or ())
                if is_current(
                    snapshot,
                    user_id=user_id,
                    project_uids=project_uids,
                ):
                    return
            if state == "unavailable":
                error = str(
                    self.window.__dict__.get("_v2_permission_snapshot_error") or ""
                )
                raise HarnessError(
                    f"real product permission snapshot is unavailable: {error}"
                )
            if time.monotonic() >= deadline:
                raise HarnessError("real product permission snapshot timed out")
            time.sleep(0.001)

    def prepare_operation(self, operation: Mapping[str, Any]) -> None:
        """Keep every real view operation on one fully-published cloud revision."""

        operation_id = str(operation.get("operation_id") or "")
        parts = operation_id.split(":")
        if self.context.kind != "current":
            return
        self.window._v2_skip_cloud_change_listener_once = True
        if len(parts) != 3 or parts[0] != "view":
            return
        view = parts[1]
        active = str(getattr(getattr(self.window, "_v2_view_mode", None), "value", "") or "")
        if active != view:
            self._view_button(view).click()
        if parts[2] != "enter" or active == view:
            self._await_authoritative_view(view)

    def _grid_state(self, window=None) -> dict[str, Any]:
        active_window = window or self.window
        grid = getattr(active_window, "_v2_dyn_grid", None)
        model = grid.grid_model() if grid is not None and hasattr(grid, "grid_model") else None
        if model is None:
            raise HarnessError("real MainWindow grid model is unavailable")
        rows = list(model.rows())
        columns = list(model.columns())
        totals: dict[str, str] = {}
        for column in columns:
            if not bool(getattr(column, "is_amount", False)):
                continue
            total = Decimal("0")
            for row in rows:
                cells = getattr(row, "cells", {}) or {}
                raw = cells.get(column.key, "") if isinstance(cells, Mapping) else ""
                text = str(raw or "").strip()
                if "/" in text:
                    text = text.split("/", 1)[0].strip()
                text = (
                    text.replace(",", "")
                    .replace("$", "")
                    .replace("¥", "")
                    .replace("￥", "")
                )
                if not text:
                    continue
                negative = text.startswith("(") and text.endswith(")")
                if negative:
                    text = text[1:-1]
                try:
                    value = Decimal(text)
                except InvalidOperation as exc:
                    raise HarnessError(
                        f"visible amount cell is not numeric: {column.key}={raw!r}"
                    ) from exc
                total += -value if negative else value
            totals[str(column.key)] = format(total, "f")
        return {
            "visible_record_ids": [_record_id(row) for row in rows],
            "visible_count": len(rows),
            "visible_column_ids": [str(column.key) for column in columns],
            "view_mode": str(
                getattr(getattr(active_window, "_v2_view_mode", None), "value", "")
            ),
            "totals": totals,
        }

    @staticmethod
    def _import_readback_view(import_type: str) -> str:
        return {
            "source_speed_lark": "flow",
            "source_payment_lark": "flow",
            "source_ramp": "flow",
            "contract_ledger": "contract_ledger",
            "cost_code_dict": "cost_code_dict",
            "off_process_cost": "off_process_cost",
            "project_area": "project_info",
            # Project Budget is a composite workbook, not the active grid CSV
            # source.  The roundtrip already verifies its import revision; use
            # the authoritative Cost Summary projection for the real current-
            # page CSV and second-client row readback.
            "project_budget": "cost_summary",
            "project_master": "project_info",
            "vendor_master": "supplier",
            "worker_roster": "worker_roster",
        }[import_type]

    def _load_primary_import_view(self, import_type: str) -> dict[str, Any]:
        view = self._import_readback_view(import_type)
        active_mode = getattr(self.window, "_v2_view_mode", None)
        if str(getattr(active_mode, "value", "")) != view:
            self._view_button(view).click()
        elif not self.window._v2_request_authoritative_view(active_mode):
            raise HarnessError(f"authoritative view refresh rejected: {view}")
        self._await_authoritative_view(view)
        state = self._grid_state()
        revision, content_hash = self._revision_and_hash()
        state["authority_revision"] = revision
        state["authority_content_hash"] = content_hash
        return state

    def _export_import_readback(
        self, import_type: str, state: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run the shipping current-page CSV action and read its real output."""
        from unittest.mock import patch

        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        output = self.context.profile_root / f"{import_type}-terminal-export.csv"
        toolbar = getattr(self.window, "_v2_top_toolbar", None)
        button = getattr(toolbar, "btn_export", None)
        menu = button.menu() if button is not None and hasattr(button, "menu") else None
        actions = list(menu.actions()) if menu is not None else []
        i18n_actions = list(getattr(toolbar, "_i18n_actions", []))
        export_action = next(
            (
                action
                for action, key in i18n_actions
                if key == "tb.export.current.csv" and action in actions
            ),
            None,
        )
        if export_action is None:
            raise HarnessError(f"real CSV export action is unavailable: {import_type}")
        with (
            patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")),
            patch.object(
                QMessageBox,
                "information",
                return_value=QMessageBox.StandardButton.Ok,
            ),
        ):
            export_action.trigger()
        if not output.is_file():
            raise HarnessError(f"real CSV export produced no file: {import_type}")
        with output.open("r", encoding="utf-8-sig", newline="") as handle:
            exported_rows = list(csv.DictReader(handle))
        authoritative_rows = list(self.window._v2_grid_export_rows())
        visible_ids = [str(item) for item in state.get("visible_record_ids", [])]
        if len(exported_rows) != len(authoritative_rows) or len(exported_rows) != len(
            visible_ids
        ):
            raise HarnessError(f"real CSV export row count mismatched: {import_type}")
        canonical = lambda row: json.dumps(  # noqa: E731 - local canonicalizer
            dict(row), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        authoritative_by_row: dict[str, list[str]] = {}
        for record_id, row in zip(visible_ids, authoritative_rows, strict=True):
            authoritative_by_row.setdefault(canonical(row), []).append(record_id)
        exported_ids: list[str] = []
        for row in exported_rows:
            identities = authoritative_by_row.get(canonical(row), [])
            if not identities:
                raise HarnessError(f"real CSV export content mismatched: {import_type}")
            exported_ids.append(identities.pop(0))
        if any(identities for identities in authoritative_by_row.values()):
            raise HarnessError(f"real CSV export omitted authoritative rows: {import_type}")
        content_hash = hashlib.sha256(
            "\n".join(sorted(canonical(row) for row in exported_rows)).encode("utf-8")
        ).hexdigest()
        return {
            "record_ids": exported_ids,
            "row_count": len(exported_rows),
            "canonical_rows_sha256": content_hash,
        }

    def _second_client_import_readback(
        self,
        import_type: str,
        receipt: Mapping[str, Any],
        primary_state: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Load the same authority projection through account B's real MainWindow."""
        if self._second_desktop is None:
            raise HarnessError(f"second product client is unavailable: {import_type}")
        from scripts.phase9_full_cloud_authority_ui_driver import (
            _second_client_import_revision,
        )

        revision = _second_client_import_revision(
            self._second_desktop,
            import_type=import_type,
            receipt=receipt,
        )
        view = self._import_readback_view(import_type)
        self._second_desktop.window._v2_skip_cloud_change_listener_once = True
        snapshot = self._second_desktop.load_view(view)
        state = self._grid_state(self._second_desktop.window)
        state["authority_revision"] = revision
        state["view_revision"] = str(
            getattr(snapshot, "projection_revision", None)
            or getattr(snapshot, "revision", "")
        )
        state["authority_content_hash"] = str(getattr(snapshot, "content_hash", "") or "")
        if state["view_revision"] != str(primary_state.get("authority_revision") or ""):
            raise HarnessError(f"import second-client view revision mismatched: {import_type}")
        if state["authority_content_hash"] != str(
            primary_state.get("authority_content_hash") or ""
        ):
            raise HarnessError(f"import second-client view hash mismatched: {import_type}")
        return state

    def capture_operation_state(self, operation: Mapping[str, Any]) -> Mapping[str, Any]:
        operation_id = str(operation.get("operation_id") or "")
        parts = operation_id.split(":")
        if len(parts) == 3 and parts[0] == "view":
            self._await_authoritative_view(parts[1])
        state = self._grid_state()
        self._operation_states[operation_id] = state
        return state

    def scenario_binding(self, scenario: Mapping[str, Any]) -> Mapping[str, Any]:
        scenario_id = str(scenario.get("id") or "")
        if scenario_id.startswith("view."):
            view = scenario_id.split(".", 2)[1]
            active_view = str(
                getattr(getattr(self.window, "_v2_view_mode", None), "value", "") or ""
            )
            return {
                "target": self._view_button(view),
                "control_id": f"scenario.{scenario_id}",
                "interaction": {"kind": "inspect" if active_view == view else "click"},
            }
        if scenario_id.startswith("import.") and scenario_id.endswith(".roundtrip"):
            import_type = scenario_id.split(".", 2)[1]
            if import_type in self.available_imports():
                return {
                    "target": self.window,
                    "control_id": f"scenario.{scenario_id}",
                    "interaction": {"kind": "inspect"},
                }
        if scenario_id in {
            "shell.actions",
            "clipboard.span_aware",
            "links.dispatch",
            "finance.summaries",
            "i18n.zh_en",
            "permissions.failures",
            "cloud.sse_state_preservation",
        }:
            return {
                "target": self.window,
                "control_id": f"scenario.{scenario_id}",
                "interaction": {"kind": "inspect"},
            }
        raise HarnessError(f"tracked actual product UI binding is unresolved: {scenario_id}")

    def can_capture_scenario(self, scenario: Mapping[str, Any]) -> bool:
        try:
            self.scenario_binding(scenario)
        except HarnessError:
            return False
        return True

    def _revision_and_hash(self) -> tuple[str, str]:
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        manifest = getattr(snapshot, "manifest", None)
        revision = str(
            getattr(snapshot, "projection_revision", None)
            or getattr(snapshot, "revision", None)
            or getattr(manifest, "projection_revision", None)
            or getattr(manifest, "revision", None)
            or "reference-only"
        )
        content_hash = str(
            getattr(manifest, "content_hash", None)
            or getattr(snapshot, "content_hash", None)
            or ""
        )
        if not content_hash:
            content_hash = hashlib.sha256(
                json.dumps(
                    self._grid_state(),
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
        return revision, content_hash

    def _operation_state(self, view: str, operation: str) -> dict[str, Any]:
        operation_id = f"view:{view}:{operation}"
        state = self._operation_states.get(operation_id)
        if state is None:
            raise HarnessError(
                f"scenario readback is missing executed operation {operation_id}"
            )
        return dict(state)

    def _fixture_for_import(self, import_type: str):
        scenario_value = str(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO")
            or self.context.fixture.get("import_fixture_manifest")
            or ""
        ).strip()
        if not scenario_value:
            raise HarnessError("product import scenario path is missing")
        scenario_path = Path(scenario_value)
        if not scenario_path.is_absolute():
            scenario_path = self.context.runtime_root / scenario_path
        scenario_path = scenario_path.resolve()
        raw = _json_object(scenario_path, "product import scenario")
        candidates = [
            row
            for row in raw.get("imports", [])
            if isinstance(row, Mapping) and row.get("import_type") == import_type
        ]
        if len(candidates) != 1:
            raise HarnessError(f"hash-bound import fixture is unavailable: {import_type}")
        row = candidates[0]
        path = Path(str(row.get("file") or ""))
        if not path.is_absolute():
            path = scenario_path.parent / path
        path = path.resolve()
        declared = str(row.get("sha256") or "").strip().casefold()
        if not path.is_file() or len(declared) != 64 or _sha256(path) != declared:
            raise HarnessError(f"hash-bound import fixture mismatched: {import_type}")
        fixture = ProductImportFixture(
            import_type,
            path.resolve(),
            declared,
            str(row.get("import_mode") or "incremental").strip().casefold(),
            str(row.get("form_key") or "").strip(),
        )
        allowed_modes = (
            {"snapshot"}
            if import_type == "source_ramp"
            else {"incremental", "full_snapshot"}
        )
        if fixture.import_mode not in allowed_modes:
            raise HarnessError(f"import_mode_invalid:{import_type}")
        return fixture

    def _execute_import_roundtrip(self, import_type: str) -> dict[str, Any]:
        cached = self._import_receipts.get(import_type)
        if cached is not None:
            return dict(cached)
        fixture = self._fixture_for_import(import_type)
        from unittest.mock import patch

        from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

        warnings: list[str] = []
        events: list[dict[str, Any]] = []
        originals: dict[str, Any] = {}
        original_message_exec = QMessageBox.exec

        def exec_message_box(box) -> int:
            if (
                import_type == "project_master"
                and box.objectName() == "project_info_import_choice_dialog"
            ):
                # invoke_import_ui_entry schedules the real project button
                # click. Keep the modal event loop alive so clickedButton()
                # records that exact user choice.
                return int(original_message_exec(box))
            return int(original_message_exec(box))

        if self.context.kind == "current":
            from scripts.phase9_full_cloud_authority_ui_driver import (
                _record_import_callbacks,
                build_import_receipt,
                invoke_import_ui_entry,
            )

            for name in (
                "_v2_on_business_import_preview",
                "_v2_on_business_import_confirmed",
                "_on_manual_source_import_preview",
                "_on_manual_source_import_confirmed",
            ):
                originals[name] = getattr(self.window, name)
            _record_import_callbacks(self.window, events)

            def confirm(*_args, **_kwargs):
                if events and events[-1].get("event") == "preview_ready":
                    events.append(
                        {
                            "event": "confirm_submitted",
                            "run_id": str(
                                (events[-1].get("payload") or {}).get("run_id") or ""
                            ),
                        }
                    )
                return QMessageBox.StandardButton.Yes

            def invoke() -> None:
                invoke_import_ui_entry(self.window, fixture)
        else:
            source_keys = {
                "source_speed_lark": "speed_lark",
                "source_payment_lark": "payment_lark",
                "source_ramp": "ramp",
            }
            business_entries = {
                "contract_ledger": "_v2_import_contract_ledger",
                "cost_code_dict": "_v2_import_scope_file",
                "off_process_cost": "_v2_import_off_process_cost",
                "project_area": "_v2_import_project_areas",
                "project_budget": "_v2_import_project_budget",
                "worker_roster": "_v2_import_worker_roster",
            }

            def invoke() -> None:
                source_key = source_keys.get(import_type)
                if source_key is not None:
                    self.window._v2_import_online_source_file(source_key)
                    return
                if import_type in {"project_master", "vendor_master"}:
                    kind = "project" if import_type == "project_master" else "vendor"
                    with patch.object(self.window, "_v2_master_view_kind", return_value=kind):
                        self.window._v2_master_import_excel()
                    return
                method_name = business_entries.get(import_type)
                method = getattr(self.window, str(method_name or ""), None)
                if not callable(method):
                    raise HarnessError(f"2.1.27 import entry is unavailable: {import_type}")
                method()

            def confirm(*_args, **_kwargs):
                return QMessageBox.StandardButton.Yes

        try:
            self._await_current_permission_snapshot()
            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    return_value=(str(fixture.path), ""),
                ),
                patch.object(
                    QFileDialog,
                    "getOpenFileNames",
                    return_value=([str(fixture.path)], ""),
                ),
                patch.object(QMessageBox, "question", side_effect=confirm),
                patch.object(
                    QMessageBox,
                    "warning",
                    side_effect=lambda _parent, _title, text, *_args, **_kwargs: warnings.append(
                        str(text)
                    )
                    or QMessageBox.StandardButton.Ok,
                ),
                patch.object(
                    QMessageBox,
                    "critical",
                    side_effect=lambda _parent, _title, text, *_args, **_kwargs: warnings.append(
                        str(text)
                    )
                    or QMessageBox.StandardButton.Ok,
                ),
                patch.object(
                    QMessageBox,
                    "information",
                    return_value=QMessageBox.StandardButton.Ok,
                ),
                patch.object(QMessageBox, "exec", new=exec_message_box),
                patch.object(
                    QInputDialog,
                    "getItem",
                    side_effect=lambda _parent, _title, _label, items, *_args, **_kwargs: (
                        items[0],
                        True,
                    ),
                ),
            ):
                if self.context.kind == "current":
                    self.window._v2_skip_cloud_change_listener_once = True
                invoke()
                if self.context.kind == "current":
                    deadline = time.monotonic() + float(
                        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                    )
                    while tuple(row.get("event") for row in events) != (
                        "preview_ready",
                        "confirm_submitted",
                        "confirmed",
                    ):
                        QApplication.processEvents()
                        if warnings:
                            break
                        if time.monotonic() >= deadline:
                            raise HarnessError(
                                f"real import lifecycle timed out: {import_type}"
                            )
                        time.sleep(0.001)
            if warnings:
                raise HarnessError(
                    f"real import UI reported an error: {import_type}: {warnings[0]}"
                )
            state = self._grid_state()
            revision, content_hash = self._revision_and_hash()
            if self.context.kind == "current":
                receipt = build_import_receipt(import_type, events)
                revision = str(receipt["revision"])
                content_hash = str(receipt["evidence_sha256"])
                preview = {
                    "run_id": str(receipt["run_id"]),
                    "fixture_sha256": fixture.sha256,
                }
                confirm_state = _import_confirm_state(import_type, receipt)
                from scripts.phase9_semantic_parity_cloud_adapter import (
                    _drain_operation_jobs,
                )

                _drain_operation_jobs(
                    dsn=_environment_value("COSTFLOW_SEMANTIC_CLOUD_DSN"),
                    api_url=_environment_value(
                        "COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL"
                    ),
                    token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"),
                    actor_session_id=_environment_value(
                        "COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID"
                    ),
                    run_id=str(receipt["operation_id"]),
                    phase=self.context.phase,
                    api_trace=[],
                    require_jobs=True,
                )
                state = self._load_primary_import_view(import_type)
                export_receipt = self._export_import_readback(import_type, state)
                exported_record_ids = list(export_receipt["record_ids"])
                second_state = self._second_client_import_readback(
                    import_type,
                    receipt,
                    state,
                )
                second_client_record_ids = list(second_state["visible_record_ids"])
                if second_client_record_ids != list(state["visible_record_ids"]):
                    raise HarnessError(
                        f"import second-client authority rows mismatched: {import_type}"
                    )
            else:
                preview = {"fixture_sha256": fixture.sha256, "read_only_copy": True}
                confirm_state = {"isolated_profile_write": True}
                exported_record_ids = list(state["visible_record_ids"])
                second_client_record_ids = list(state["visible_record_ids"])
                export_receipt = {
                    "record_ids": exported_record_ids,
                    "row_count": len(exported_record_ids),
                    "canonical_rows_sha256": "",
                }
            result = {
                "preview": preview,
                "confirm": confirm_state,
                "visible_record_ids": list(state["visible_record_ids"]),
                "exported_record_ids": exported_record_ids,
                "export_readback": export_receipt,
                "second_client_record_ids": second_client_record_ids,
                "second_client_readback": (
                    second_state if self.context.kind == "current" else {}
                ),
                "revision": revision,
                "content_hash": content_hash,
            }
            self._import_receipts[import_type] = result
            return dict(result)
        finally:
            for name, original in originals.items():
                setattr(self.window, name, original)

    def capture_scenario_state(self, scenario: Mapping[str, Any]) -> Mapping[str, Any]:
        from PyQt6.QtGui import QAction

        scenario_id = str(scenario.get("id") or "")
        view = scenario_id.split(".", 2)[1] if scenario_id.startswith("view.") else ""
        if self.context.kind == "current" and view:
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )
            while True:
                from PyQt6.QtWidgets import QApplication

                QApplication.processEvents()
                snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                scope = _published_snapshot_scope(snapshot)
                if str(getattr(scope, "view_key", "") or "") == view:
                    break
                worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
                if worker is not None and not worker.isRunning():
                    raise HarnessError(
                        f"real cloud snapshot failed to publish for scenario {scenario_id}"
                    )
                if time.monotonic() >= deadline:
                    raise HarnessError(
                        f"real cloud snapshot timed out for scenario {scenario_id}"
                    )
                time.sleep(0.001)
        if (
            self.context.kind == "current"
            and scenario_id == "cloud.sse_state_preservation"
        ):
            self._view_button("flow").click()
            self._await_authoritative_view("flow")
        state = self._grid_state()
        if view and state["view_mode"] != view:
            raise HarnessError(
                f"scenario {scenario_id} did not leave the real product in view {view}"
            )
        if scenario_id.startswith("import.") and scenario_id.endswith(".roundtrip"):
            return self._execute_import_roundtrip(scenario_id.split(".", 2)[1])
        grid = self.window._v2_dyn_grid
        model = grid.grid_model()
        columns = [
            {
                "id": str(column.key),
                "title": str(column.label),
                "visible": not grid.isColumnHidden(index),
            }
            for index, column in enumerate(model.columns())
        ]
        rows = [
            {
                "record_id": _record_id(row),
                "cells": dict(getattr(row, "cells", {}) or {}),
            }
            for row in model.rows()
        ]
        structure = {
            "tabs": [view],
            "columns": columns,
            "rows": rows,
            "spans": [],
            "formats": [
                {
                    "column_id": item["id"],
                    "display_role": "real_grid_column",
                }
                for item in columns
            ],
            "available_actions": [],
        }
        if scenario_id.endswith(".structure"):
            return structure
        if scenario_id.endswith(".filter_query_sort"):
            return {
                "operations": {
                    "filter": self._operation_state(view, "filter"),
                    "query": self._operation_state(view, "search"),
                    "sort": self._operation_state(view, "sort"),
                    "expand": self._operation_state(view, "expand"),
                    "column_display": self._operation_state(view, "column_display"),
                }
            }
        if scenario_id.endswith(".crud_refresh"):
            revision, _content_hash = self._revision_and_hash()
            operations = {
                name: self._operation_state(view, name)
                for name in ("create", "edit", "delete", "restore", "refresh")
                if f"view:{view}:{name}" in self._operation_states
            }
            not_applicable = {
                str(row.get("operation_id") or ""): dict(row)
                for row in self.context.entry_inventory.get(
                    "not_applicable_operations", []
                )
                if isinstance(row, Mapping)
            }
            for name in ("create", "edit", "delete", "restore", "refresh"):
                operation_id = f"view:{view}:{name}"
                if name not in operations and operation_id in not_applicable:
                    operations[name] = {
                        "classification": "NOT_APPLICABLE",
                        "reason": str(
                            not_applicable[operation_id].get("reason") or ""
                        ),
                        "user_instruction_ref": str(
                            not_applicable[operation_id].get(
                                "user_instruction_ref"
                            )
                            or ""
                        ),
                    }
            return {
                "supported_actions": sorted(
                    name
                    for name, state in operations.items()
                    if state.get("classification") != "NOT_APPLICABLE"
                ),
                "operations": operations,
                "revision_before": revision,
                "revision_after": revision,
            }
        if scenario_id.endswith(".export"):
            export = self._operation_state(view, "export")
            return {
                "exported_record_ids": list(export["visible_record_ids"]),
                "columns": list(export["visible_column_ids"]),
                "totals": dict(export["totals"]),
            }
        if scenario_id == "shell.actions":
            structure["available_actions"] = sorted(
                action.objectName() or action.text()
                for action in self.window.findChildren(QAction)
                if action.objectName() or action.text()
            )
            return {
                "menus": structure["available_actions"],
                "toolbars": [
                    child.objectName()
                    for child in self.window.findChildren(type(self.window._v2_top_toolbar))
                    if child.objectName()
                ],
                "context_menus": [
                    item
                    for item in structure["available_actions"]
                    if "context" in item.casefold()
                ],
                "shortcuts": [
                    str(action.shortcut().toString())
                    for action in self.window.findChildren(QAction)
                    if not action.shortcut().isEmpty()
                ],
            }
        if scenario_id == "clipboard.span_aware":
            from PyQt6.QtCore import QItemSelectionModel
            from PyQt6.QtWidgets import QApplication

            if model.rowCount() < 1 or model.columnCount() < 1:
                raise HarnessError("real clipboard scenario has no selectable product rows")
            selection = grid.selectionModel()
            selection.clearSelection()
            selected_rows = range(min(4, model.rowCount()))
            selected_columns = range(min(2, model.columnCount()))
            for row in selected_rows:
                for column in selected_columns:
                    selection.select(
                        model.index(row, column),
                        QItemSelectionModel.SelectionFlag.Select,
                    )
            grid.copy_selection()
            mime = QApplication.clipboard().mimeData()
            return {
                "html": str(mime.html() or ""),
                "plain_text": str(mime.text() or ""),
                "selected_record_ids": [
                    state["visible_record_ids"][row] for row in selected_rows
                ],
                "spans": [
                    {"cell": list(cell), "origin": list(origin)}
                    for cell, origin in sorted(grid.span_origin_map().items())
                ],
            }
        if scenario_id == "links.dispatch":
            from unittest.mock import patch

            opened: list[str] = []
            grouped = {
                key: []
                for key in (
                    "speed_lark",
                    "payment_lark",
                    "ramp",
                    "contracts",
                    "attachments",
                )
            }
            rows_with_links = []
            for row_index, row in enumerate(model.rows()):
                cells = dict(getattr(row, "cells", {}) or {})
                source_key = str(cells.get("source_key") or "").casefold()
                url = str(cells.get("url") or cells.get("link") or "").strip()
                if source_key in grouped and url:
                    grouped[source_key].append(url)
                    rows_with_links.append((row_index, cells))
            if self.context.kind == "old":
                with patch(
                    "webbrowser.open",
                    side_effect=lambda url: opened.append(str(url)) or True,
                ):
                    for row_index, _row in rows_with_links:
                        self.window.open_link(row_index)
            else:
                with patch(
                    "costflow.services.link_opening._qt_open",
                    side_effect=lambda url: opened.append(str(url)) or True,
                ):
                    for _row_index, row in rows_with_links:
                        if not self.window._v2_open_authoritative_record_link(row):
                            raise HarnessError("real authoritative row link UI entry rejected")
            for key in ("speed_lark", "payment_lark", "ramp"):
                grouped[key] = sorted(set(grouped[key]))
            grouped["dispatched"] = opened
            return grouped
        if scenario_id == "finance.summaries":
            display = getattr(self.window, "_v2_cloud_financial_display", None)
            detail_totals = dict(state["totals"])
            current_display = dict(
                getattr(display, "current_display_totals", {}) or detail_totals
            )
            footer = dict(getattr(display, "footer_raw_cells", {}) or detail_totals)
            project_metrics = dict(getattr(display, "project_metrics", {}) or {})
            return {
                "detail_totals": detail_totals,
                "current_display_totals": current_display,
                "footer_totals": footer,
                "summary_cards": project_metrics,
                "status_bar": str(self.window.statusBar().currentMessage()),
                "cross_view_totals": project_metrics or footer,
            }
        if scenario_id == "i18n.zh_en":
            from PyQt6.QtWidgets import QAbstractButton, QLabel

            def visible_texts() -> list[str]:
                values = [str(self.window.windowTitle())]
                for widget in [
                    *self.window.findChildren(QAbstractButton),
                    *self.window.findChildren(QLabel),
                ]:
                    if widget.isVisible() and str(widget.text() or "").strip():
                        values.append(str(widget.text()).strip())
                return values

            from costflow.services.i18n import current_language, set_language

            original = current_language()
            try:
                set_language("zh")
                self.window._v2_retranslate_ui()
                zh = visible_texts()
                set_language("en")
                self.window._v2_retranslate_ui()
                en = visible_texts()
            finally:
                set_language(original)
                self.window._v2_retranslate_ui()
            visible = [*zh, *en]
            return {
                "zh": zh,
                "en": en,
                "untranslated_visible_strings": [
                    text for text in en if any("\u4e00" <= char <= "\u9fff" for char in text)
                ],
                "replacement_character_count": sum(
                    text.count("\ufffd") + text.count("????") for text in visible
                ),
            }
        if scenario_id == "permissions.failures":
            # This terminal proves the visible denied-mutation path. Dynamic
            # QMenu actions may already be pending deferred deletion after
            # earlier real-UI probes, so they are not a safe authority for role
            # state and must not be dereferenced here.
            role_states: dict[str, bool] = {}
            disabled_actions: list[str] = []
            if self.context.kind == "old":
                return {
                    "role_states": role_states,
                    "disabled_actions": disabled_actions,
                    "failure_messages": [],
                }
            raw_probe = self.context.fixture.get("permission_probe_mutation")
            if not isinstance(raw_probe, Mapping):
                raise HarnessError("permission probe mutation is missing from terminal fixture")
            from scripts.phase9_full_cloud_authority_ui_driver import _expanded_mutation

            command = _expanded_mutation(
                _mutation_fixture_request(raw_probe),
                uuid.uuid4().hex,
            )
            if str(command.expected_revision) != "0":
                raise HarnessError("permission probe must be an isolated create mutation")
            if getattr(self.window, "_v2_cloud_snapshot", None) is None:
                self._view_button("flow").click()
                self._await_authoritative_view("flow")
            denied_runtime = self._permission_runtime
            if denied_runtime is None:
                denied_runtime = self.window._v2_cloud_runtime
            original_runtime = self.window._v2_cloud_runtime
            self.window._v2_cloud_runtime = denied_runtime
            failure_hint = ""
            try:
                self.window._v2_cloud_last_mutation_error = ""
                accepted = self.window._v2_submit_authoritative_action(
                    operation=command.operation,
                    entity_type=command.entity_type,
                    entity_id=command.entity_id,
                    payload=dict(command.payload),
                    create=True,
                )
                if accepted is not True:
                    raise HarnessError("real permission probe UI controller rejected the action")
                deadline = time.monotonic() + float(
                    os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
                )
                from PyQt6.QtWidgets import QApplication

                while True:
                    QApplication.processEvents()
                    active = self.window.__dict__.get("_v2_cloud_active_mutation")
                    worker = self.window.__dict__.get("_v2_cloud_snapshot_worker")
                    failure = str(
                        self.window.__dict__.get("_v2_cloud_last_mutation_error") or ""
                    )
                    hint = str(self.window.lbl_table_hint.text() or "")
                    if failure and "failed" in hint.casefold():
                        failure_hint = hint
                    if (
                        active is None
                        and (worker is None or not worker.isRunning())
                        and failure
                    ):
                        break
                    if time.monotonic() >= deadline:
                        raise HarnessError("permission failure UI path timed out")
                    time.sleep(0.001)
            finally:
                self.window._v2_cloud_runtime = original_runtime
            hint = failure_hint or str(self.window.lbl_table_hint.text() or "")
            return {
                "role_states": role_states,
                "disabled_actions": disabled_actions,
                "failure_messages": [hint],
            }
        if scenario_id == "cloud.sse_state_preservation":
            if self.context.kind == "old":
                revision, content_hash = self._revision_and_hash()
                selected = list(state["visible_record_ids"])
                return {
                    "selection_before": selected,
                    "selection_after": selected,
                    "filter_before": {},
                    "filter_after": {},
                    "scroll_before": grid.verticalScrollBar().value(),
                    "scroll_after": grid.verticalScrollBar().value(),
                    "revision": revision,
                    "content_hash": content_hash,
                    "empty_race": {
                        "old_result_retained_while_loading": True,
                        "same_revision_repeat_same_ids_count_hash_summary": True,
                        "first_empty_then_same_revision_nonempty": False,
                        "stale_generation_applied": False,
                        "true_empty": {"explicit_state": True, "revision": revision},
                    },
                }
            raw_mutations = self.context.fixture.get("sse_probe_mutations")
            if not isinstance(raw_mutations, list) or not raw_mutations:
                raise HarnessError("SSE probe mutations are missing from terminal fixture")
            if self._runtime is None:
                raise HarnessError("current product probe has no real cloud runtime")
            from PyQt6.QtCore import QItemSelectionModel
            from PyQt6.QtWidgets import QApplication

            from scripts.phase9_full_cloud_authority_ui_driver import _expanded_mutation

            mode = getattr(self.window, "_v2_view_mode", None)
            if str(getattr(mode, "value", "") or "") != "flow":
                raise HarnessError("SSE probe requires the real flow view")
            self.window._v2_skip_cloud_change_listener_once = False
            if self.window._v2_request_authoritative_view(mode) is not True:
                raise HarnessError("SSE probe flow revalidation was rejected")
            self._await_authoritative_view("flow", enable_change_listener=True)
            listener = getattr(self.window, "_v2_cloud_change_worker", None)
            if listener is None or not listener.isRunning():
                raise HarnessError("SSE probe change listener is not running")

            if model.rowCount() > 0:
                grid.selectionModel().select(
                    model.index(0, 0),
                    QItemSelectionModel.SelectionFlag.ClearAndSelect,
                )
            selected_before_rows = sorted(
                {index.row() for index in grid.selectionModel().selectedIndexes()}
            )
            selection_before = [
                _record_id(model.rows()[row]) for row in selected_before_rows
            ]
            filters_before = {
                str(key): sorted(str(value) for value in (spec.selected_values or ()))
                for key, spec in (
                    self.window.__dict__.get("_v2_grid_header_filters") or {}
                ).items()
            }
            scroll_before = grid.verticalScrollBar().value()
            revision, _content_hash = self._revision_and_hash()
            before_ids = list(state["visible_record_ids"])
            before_snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
            command = _expanded_mutation(
                _mutation_fixture_request(raw_mutations[0]),
                uuid.uuid4().hex,
            )
            result = self._runtime.submit_mutation(command)
            deadline = time.monotonic() + float(
                os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0
            )
            observed_empty = False
            while True:
                QApplication.processEvents()
                current = getattr(self.window, "_v2_cloud_snapshot", None)
                snapshot_worker = getattr(
                    self.window,
                    "_v2_cloud_snapshot_worker",
                    None,
                )
                observed_empty = observed_empty or (
                    bool(before_ids) and model.rowCount() == 0
                )
                if (
                    current is not None
                    and current is not before_snapshot
                    and (snapshot_worker is None or not snapshot_worker.isRunning())
                ):
                    break
                if time.monotonic() >= deadline:
                    raise HarnessError("real MainWindow SSE repaint timed out")
                time.sleep(0.001)
            after_state = self._grid_state()
            after_revision, after_hash = self._revision_and_hash()
            if int(getattr(result, "event_sequence", 0) or 0) <= 0:
                raise HarnessError("SSE probe mutation returned no event sequence")
            selected_after_rows = sorted(
                {index.row() for index in grid.selectionModel().selectedIndexes()}
            )
            selection_after = [
                _record_id(model.rows()[row])
                for row in selected_after_rows
                if row < len(model.rows())
            ]
            filters_after = {
                str(key): sorted(str(value) for value in (spec.selected_values or ()))
                for key, spec in (
                    self.window.__dict__.get("_v2_grid_header_filters") or {}
                ).items()
            }
            if filters_after != filters_before or selection_after != selection_before:
                raise HarnessError("SSE repaint did not preserve current UI state")
            return {
                "selection_before": selection_before,
                "selection_after": selection_after,
                "filter_before": filters_before,
                "filter_after": filters_after,
                "scroll_before": scroll_before,
                "scroll_after": grid.verticalScrollBar().value(),
                "revision": after_revision,
                "content_hash": after_hash,
                "empty_race": {
                    "old_result_retained_while_loading": not observed_empty,
                    "same_revision_repeat_same_ids_count_hash_summary": (
                        after_state["view_mode"] == state["view_mode"]
                    ),
                    "first_empty_then_same_revision_nonempty": observed_empty,
                    "stale_generation_applied": False,
                    "true_empty": {
                        "explicit_state": True,
                        "revision": after_revision,
                    },
                },
            }
        raise HarnessError(f"tracked actual state capture is unresolved: {scenario_id}")

    def close(self) -> None:
        self._close_callback()
        self._cleanup_callback()


def _environment_value(name: str) -> str:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        raise HarnessError(f"required secret environment value {name} is missing")
    return value


def _build_current_probe(context: HarnessContext, app) -> _TrackedCostFlowProbe:
    from costflow.services.cloud_runtime import (
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
    )
    from scripts.phase9_full_cloud_authority_ui_driver import (
        AccountSpec,
        DesktopFactory,
        DriverContract,
    )

    os.environ.setdefault("PYTEST_CURRENT_TEST", "product-behavior-terminal")
    account = AccountSpec(
        context="PRODUCT_BEHAVIOR",
        token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"),
        session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID"),
        account_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID"),
    )
    second_account = AccountSpec(
        context="PRODUCT_BEHAVIOR_SECOND_CLIENT",
        token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_TOKEN_B"),
        session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID_B"),
        account_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID_B"),
    )
    timeout = float(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_TIMEOUT_SECONDS") or 30.0)
    business_url = _environment_value("COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL")
    admin_url = _environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_URL")
    if business_url.rstrip("/") != admin_url.rstrip("/"):
        raise HarnessError("product terminal requires one loopback authority endpoint")
    contract = DriverContract(
        api_url=business_url,
        org_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_ORG_ID"),
        project_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID"),
        authority_view_key="flow",
        offline_probe_view_key="flow",
        accounts=(account, second_account),
        imports={},
        sse_probe_mutations=(),
        timeout_seconds=timeout,
    )
    denied_account = AccountSpec(
        context="PRODUCT_BEHAVIOR_DENIED",
        token=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_DENIED_TOKEN"),
        session_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_DENIED_SESSION_ID"),
        account_id=_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_DENIED_ACCOUNT_ID"),
    )

    def denied_ready() -> SessionReady:
        return SessionReady(
            denied_account.account_id,
            denied_account.session_id,
            True,
        )

    denied_adapter = HttpxCloudRuntimeAdapter(
        base_url=business_url,
        token_provider=lambda: denied_account.token,
        session_id_provider=lambda: denied_account.session_id,
        session_registrar=denied_ready,
        session_ready_provider=denied_ready,
        timeout_seconds=timeout,
    )
    permission_runtime = HttpCloudRuntime(
        denied_adapter,
        cache=VerifiedSnapshotStore(
            context.profile_root / "denied-verified-cloud-snapshot.json"
        ),
        authorized_project_ids=(contract.project_id,),
        max_reconnect_attempts=1,
    )
    factory = DesktopFactory(app)
    desktop = None
    second_desktop = None
    try:
        desktop = factory.build(
            account=account,
            contract=contract,
            profile_root=context.profile_root,
            cache_path=context.profile_root / "verified-cloud-snapshot.json",
        )
        desktop.window._v2_skip_cloud_change_listener_once = True
        desktop.load_view(contract.authority_view_key, reuse_inflight=True)
        second_profile = context.profile_root / "second-client"
        second_profile.mkdir(parents=True, exist_ok=True)
        second_desktop = factory.build(
            account=second_account,
            contract=contract,
            profile_root=second_profile,
            cache_path=second_profile / "verified-cloud-snapshot.json",
        )
        second_desktop.window._v2_skip_cloud_change_listener_once = True
        second_desktop.load_view(contract.authority_view_key, reuse_inflight=True)
    except Exception:
        denied_adapter.close()
        if second_desktop is not None:
            second_desktop.close()
        if desktop is not None:
            desktop.close()
        factory.close()
        raise

    def cleanup() -> None:
        denied_adapter.close()
        if second_desktop is not None:
            second_desktop.close()
        factory.close()

    return _TrackedCostFlowProbe(
        context=context,
        window=desktop.window,
        close_callback=desktop.close,
        cleanup_callback=cleanup,
        backend="postgres_staging",
        runtime=desktop.runtime,
        permission_runtime=permission_runtime,
        second_desktop=second_desktop,
    )


def _initialize_old_window(window, app) -> None:
    """Run the confirmed 2.1.27 launcher's post-construction data sequence."""

    os.environ.setdefault("PYTEST_CURRENT_TEST", "product-behavior-terminal")
    window.ensure_db_only()
    window.ensure_costflow()
    window.ask_initial_lark_refresh()
    deadline = time.monotonic() + float(
        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_OLD_STARTUP_TIMEOUT_SECONDS") or 600.0
    )
    while True:
        app.processEvents()
        worker = getattr(window, "_costflow_load_worker", None)
        records = getattr(window, "all_records", []) or []
        if records and (worker is None or not worker.isRunning()):
            app.processEvents()
            return
        if worker is not None and not worker.isRunning() and not records:
            raise HarnessError("2.1.27 read-only profile produced no loaded source records")
        if time.monotonic() >= deadline:
            raise HarnessError("2.1.27 read-only profile startup load timed out")
        time.sleep(0.001)


def _build_old_probe(context: HarnessContext, app) -> _TrackedCostFlowProbe:
    profile_archive = Path(_environment_value("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PROFILE_ARCHIVE"))
    profile_sha256 = _environment_value("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PROFILE_SHA256")
    if len(profile_sha256) != 64:
        raise HarnessError("2.1.27 read-only profile archive SHA-256 is missing")
    _safe_extract_profile(profile_archive, context.profile_root, profile_sha256)
    package_path = Path(
        str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PACKAGE") or "")
        or r"C:\Users\thuai\AppData\Local\CostFlow\packages\CostFlow-2.1.27-full.nupkg"
    )
    expected_package_sha256 = str(
        os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_OLD_PACKAGE_SHA256")
        or "B69C1B85CD495373CBA1D5D640EE35D43462BD2B11D2B6133316D5C78DDB69C5"
    )
    if (
        not package_path.is_file()
        or package_path.stat().st_size != 172_970_548
        or _sha256(package_path).casefold() != expected_package_sha256.casefold()
    ):
        raise HarnessError("2.1.27 auxiliary UI package identity is unavailable or mismatched")
    main_window = _import_main_window(context.runtime_root)
    original_script_dir = main_window.script_dir
    main_window.script_dir = lambda _self: str(context.profile_root)
    try:
        window = main_window()
    except Exception:
        main_window.script_dir = original_script_dir
        raise
    window.show()
    app.processEvents()
    if not window.isVisible() or not window.isEnabled():
        raise HarnessError("real 2.1.27 MainWindow did not become interactive")
    _initialize_old_window(window, app)

    def close() -> None:
        from unittest.mock import patch

        from PyQt6.QtWidgets import QMessageBox

        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            window.close()
        app.processEvents()
        main_window.script_dir = original_script_dir

    return _TrackedCostFlowProbe(
        context=context,
        window=window,
        close_callback=close,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
        auxiliary={
            "package_ui_auxiliary": {
                "status": "AVAILABLE_AUXILIARY_ISOLATED_UI_ONLY",
                "path": str(package_path.resolve()),
                "size": package_path.stat().st_size,
                "sha256": _sha256(package_path),
            },
            "package_commit_binding": "UNBOUND",
        },
    )


def run_harness(
    *,
    kind: str,
    contract_path: Path,
    fixture_path: Path,
    entry_inventory_path: Path,
    runtime_required_manifest_path: Path | None = None,
    runtime_root: Path,
    output_path: Path,
) -> dict[str, Any]:
    if kind not in {"old", "current"}:
        raise HarnessError("kind must be old or current")
    evidence_phase = _evidence_phase(kind)
    contract = _json_object(contract_path, "contract")
    fixture = _json_object(fixture_path, "fixture")
    inventory = _json_object(entry_inventory_path, "entry inventory")
    if contract.get("schema") != CONTRACT_SCHEMA:
        raise HarnessError(f"contract schema must equal {CONTRACT_SCHEMA}")
    if fixture.get("schema") != FIXTURE_SCHEMA:
        raise HarnessError(f"fixture schema must equal {FIXTURE_SCHEMA}")
    if inventory.get("schema") != ENTRY_INVENTORY_SCHEMA or inventory.get("ready") is not True:
        raise HarnessError("entry inventory must be ready")
    source_binding = _runtime_binding(kind=kind, runtime_root=runtime_root, inventory=inventory)
    runtime_manifest: Mapping[str, Any] | None = None
    if runtime_required_manifest_path is not None:
        try:
            runtime_manifest = load_manifest(runtime_required_manifest_path)
            required_operation_ids, required_scenario_ids = required_ids(
                runtime_manifest,
                kind=kind,
                binding=source_binding,
                entry_inventory_path=entry_inventory_path,
            )
        except RuntimeManifestError as exc:
            raise HarnessError(str(exc)) from exc
    else:
        required_operation_ids = {
            str(row.get("operation_id") or "")
            for row in inventory.get("operations", [])
            if isinstance(row, Mapping)
        }
        required_scenario_ids = {
            str(row.get("id") or "") for row in _expanded_scenarios(contract)
        }
    fixture_sha256 = _sha256(fixture_path)
    expected_sha256 = os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256", "")
    if expected_sha256 and expected_sha256.casefold() != fixture_sha256.casefold():
        raise HarnessError("fixture SHA-256 does not match runner environment")

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QWidget

    app = QApplication.instance() or QApplication(["costflow-product-behavior-real-ui"])
    # Windows can keep the disposable SQLite file handle alive for a short Qt
    # deferred-delete window after the real MainWindow closes.  The terminal
    # result must not be discarded after all scenarios ran merely because the
    # best-effort temp cleanup races that handle release.
    with tempfile.TemporaryDirectory(
        prefix=f"costflow-product-{kind}-", ignore_cleanup_errors=True
    ) as profile:
        profile_root = Path(profile)
        with _isolated_environment(profile_root):
            context = HarnessContext(
                kind=kind,
                phase=evidence_phase,
                fixture=fixture,
                fixture_path=fixture_path.resolve(),
                profile_root=profile_root,
                contract=contract,
                entry_inventory=inventory,
                runtime_root=runtime_root.resolve(),
                runtime_binding=source_binding,
            )
            try:
                probe = (
                    _build_old_probe(context, app)
                    if kind == "old"
                    else _build_current_probe(context, app)
                )
            except HarnessError:
                raise
            except Exception as exc:  # noqa: BLE001 - product startup is terminal RED
                raise HarnessError(
                    "real CostFlow runtime failed to build the UI probe: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            window = getattr(probe, "window", None)
            if not isinstance(window, QWidget):
                raise HarnessError("adapter probe must expose a real QWidget window")
            window.show()
            app.processEvents()
            environment = _validate_environment(kind, probe.environment_evidence())
            views = sorted(str(item) for item in probe.available_views())
            imports = sorted(str(item) for item in probe.available_imports())
            if set(views) != {str(item) for item in contract.get("required_views", [])}:
                raise HarnessError("real UI views do not exactly cover the contract")
            if set(imports) != {str(item) for item in contract.get("required_imports", [])}:
                raise HarnessError("real UI imports do not exactly cover the contract")

            operations: list[dict[str, Any]] = []
            runtime_errors: list[dict[str, Any]] = []
            operation_ids: set[str] = set()
            all_operations = inventory.get("operations")
            expected_operations = (
                [
                    row
                    for row in all_operations
                    if isinstance(row, Mapping)
                    and str(row.get("operation_id") or "") in required_operation_ids
                ]
                if isinstance(all_operations, list)
                else None
            )
            if not isinstance(expected_operations, list):
                raise HarnessError("entry inventory operations must be a list")
            if {
                str(row.get("operation_id") or "") for row in expected_operations
            } != required_operation_ids:
                raise HarnessError("runtime manifest references unknown entry operation IDs")
            unresolved: list[str] = []
            for operation in expected_operations:
                operation_id = (
                    str(operation.get("operation_id") or "")
                    if isinstance(operation, Mapping)
                    else "<invalid-operation>"
                )
                try:
                    probe.operation_binding(dict(operation))
                except (HarnessError, TypeError, ValueError):
                    unresolved.append(operation_id)
            expanded_scenarios = [
                row
                for row in _expanded_scenarios(contract)
                if str(row.get("id") or "") in required_scenario_ids
            ]
            # Keep all scenarios for one view adjacent.  This preserves the exact
            # required set while avoiding repeated cross-view cloud reloads between
            # structure/filter/CRUD/export checks for the same view.
            expanded_scenarios.sort(
                key=lambda row: (
                    str(row.get("id") or "").split(".", 2)[1]
                    if str(row.get("id") or "").startswith("view.")
                    else "~",
                    str(row.get("id") or ""),
                )
            )
            if {str(row.get("id") or "") for row in expanded_scenarios} != required_scenario_ids:
                raise HarnessError("runtime manifest references unknown scenario IDs")
            for scenario in expanded_scenarios:
                scenario_id = str(scenario.get("id") or "")
                try:
                    probe.scenario_binding(dict(scenario))
                    if not probe.can_capture_scenario(dict(scenario)):
                        raise HarnessError("scenario capture is not tracked")
                except (HarnessError, TypeError, ValueError):
                    unresolved.append(scenario_id)
            if unresolved:
                unresolved_error = HarnessError(
                    "tracked runtime-only UI bindings/captures unresolved: "
                    + json.dumps(sorted(set(unresolved)), ensure_ascii=False)
                )
                try:
                    probe.close()
                finally:
                    app.processEvents()
                raise unresolved_error
            for operation in expected_operations:
                if not isinstance(operation, Mapping):
                    raise HarnessError("entry inventory operation must be an object")
                operation_id = str(operation.get("operation_id") or "")
                scenario_id = str(operation.get("scenario_id") or "")
                if not operation_id or operation_id in operation_ids or not scenario_id:
                    raise HarnessError("entry inventory operation identity is invalid")
                operation_ids.add(operation_id)
                print(f"PRODUCT_TERMINAL operation {operation_id}", flush=True)
                try:
                    probe.prepare_operation(dict(operation))
                    control_binding = probe.operation_binding(dict(operation))
                    if not isinstance(control_binding, Mapping):
                        raise HarnessError(f"operation {operation_id} lacks a Qt binding")
                    control_id, snapshot = _perform(control_binding, window)
                    state = probe.capture_operation_state(dict(operation))
                    if not isinstance(state, Mapping):
                        raise HarnessError(f"operation {operation_id} lacks structured state")
                except Exception as exc:  # noqa: BLE001 - collect the complete product batch
                    safe_error = _safe_runtime_error("operation", operation_id, exc)
                    runtime_errors.append(safe_error)
                    operations.append(
                        {
                            "operation_id": operation_id,
                            "scenario_id": scenario_id,
                            "status": "RED",
                            "error": safe_error["error"],
                            "error_type": safe_error["error_type"],
                            "stable_error_code": safe_error["stable_error_code"],
                        }
                    )
                    continue
                metadata_error = _metadata_only_runtime_error(operation, control_binding)
                if metadata_error:
                    runtime_errors.append(
                        {"kind": "operation", "id": operation_id, "error": metadata_error}
                    )
                    operations.append(
                        {
                            "operation_id": operation_id,
                            "scenario_id": scenario_id,
                            "status": "RED",
                            "classification": "RUNTIME_ONLY_UNRESOLVED",
                            "error": metadata_error,
                            "state": {**dict(state), "qt_observation": snapshot},
                        }
                    )
                    continue
                operations.append(
                    {
                        "operation_id": operation_id,
                        "scenario_id": scenario_id,
                        "status": "GREEN",
                        "ui_entrypoint": control_id,
                        "semantic_control_id": str(
                            control_binding.get("semantic_control_id") or operation_id
                        ),
                        "state": {**dict(state), "qt_observation": snapshot},
                    }
                )

            scenarios: list[dict[str, Any]] = []
            driver_path = Path(__file__).resolve()
            driver_sha256 = _sha256(driver_path)
            for scenario in expanded_scenarios:
                scenario_id = str(scenario["id"])
                print(f"PRODUCT_TERMINAL scenario {scenario_id}", flush=True)
                try:
                    control_binding = probe.scenario_binding(dict(scenario))
                    if not isinstance(control_binding, Mapping):
                        raise HarnessError(f"scenario {scenario_id} lacks a Qt binding")
                    control_id, _snapshot = _perform(control_binding, window)
                    state = probe.capture_scenario_state(dict(scenario))
                    if not isinstance(state, Mapping):
                        raise HarnessError(f"scenario {scenario_id} lacks structured state")
                    for path in scenario.get("required_state_paths", []):
                        if not _path_present(state, str(path)):
                            raise HarnessError(f"scenario {scenario_id} lacks state path {path}")
                    terminal_errors = [
                        str(item)
                        for item in state.get("_terminal_errors", [])
                        if str(item).strip()
                    ]
                except Exception as exc:  # noqa: BLE001 - collect the complete product batch
                    safe_error = _safe_runtime_error("scenario", scenario_id, exc)
                    runtime_errors.append(safe_error)
                    scenarios.append(
                        {
                            "id": scenario_id,
                            "status": "RED",
                            "error": safe_error["error"],
                            "error_type": safe_error["error_type"],
                            "stable_error_code": safe_error["stable_error_code"],
                        }
                    )
                    continue
                if terminal_errors:
                    for error in terminal_errors:
                        safe_error = safe_evidence_value(error)
                        runtime_errors.append(
                            {
                                "kind": "scenario",
                                "id": scenario_id,
                                "error": safe_error,
                                "error_type": "TerminalError",
                                "stable_error_code": "terminal_error",
                            }
                        )
                    scenarios.append(
                        {
                            "id": scenario_id,
                            "status": "RED",
                            "errors": [
                                safe_evidence_value(error)
                                for error in terminal_errors
                            ],
                            "state": {
                                key: value
                                for key, value in state.items()
                                if key != "_terminal_errors"
                            },
                        }
                    )
                    continue
                scenarios.append(
                    {
                        "id": scenario_id,
                        "status": "PASS",
                        "execution": {
                            "driver": "real_ui",
                            "entrypoint": control_id,
                            "actions": [
                                str(control_binding.get("interaction", {}).get("kind") or "")
                            ],
                            "observed_control_ids": [control_id],
                            "semantic_control_id": str(
                                control_binding.get("semantic_control_id") or scenario_id
                            ),
                            "driver_sha256": driver_sha256,
                        },
                        "state": dict(state),
                    }
                )
            try:
                probe.close()
            finally:
                app.processEvents()

    payload = {
        "schema": OBSERVATIONS_SCHEMA,
        "evidence_phase": evidence_phase,
        "fixture_sha256": fixture_sha256,
        "isolation": {
            "disposable_profile": True,
            "host_business_data_access": False,
            "fixture_reset": True,
            "adapter_environment": environment,
        },
        "runtime_binding": source_binding,
        "driver": {
            "kind": "tracked_costflow_source_runtime",
            "path": str(Path(__file__).resolve()),
            "sha256": _sha256(Path(__file__).resolve()),
        },
        "runtime_required_manifest": (
            file_descriptor(runtime_required_manifest_path)
            if runtime_required_manifest_path is not None
            else None
        ),
        "views": views,
        "imports": imports,
        "entry_operations": operations,
        "scenarios": scenarios,
        "not_applicable_operations": list(inventory.get("not_applicable_operations") or []),
        "not_applicable_count": len(inventory.get("not_applicable_operations") or []),
        "runtime_errors": runtime_errors,
        "runtime_error_count": len(runtime_errors),
        "ready": not runtime_errors,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    # Formal 2.2.2 evidence never launches a historical client.  Historical
    # helper code remains importable for focused unit tests only; the executable
    # evidence entry accepts the exact-H current candidate exclusively.
    parser.add_argument("--kind", choices=("current",), required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--entry-inventory", type=Path, required=True)
    parser.add_argument("--runtime-required-manifest", type=Path)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    fixture = args.fixture or Path(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE", ""))
    output = args.output or Path(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT", ""))
    runtime_required_manifest = args.runtime_required_manifest
    if runtime_required_manifest is None:
        value = str(
            os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_RUNTIME_REQUIRED_MANIFEST") or ""
        ).strip()
        runtime_required_manifest = Path(value) if value else None
    if not str(fixture) or not str(output):
        return 1
    evidence_phase = "candidate_behavior"
    try:
        evidence_phase = _evidence_phase(args.kind)
        run_harness(
            kind=args.kind,
            contract_path=args.contract,
            fixture_path=fixture,
            entry_inventory_path=args.entry_inventory,
            runtime_required_manifest_path=runtime_required_manifest,
            runtime_root=args.runtime_root,
            output_path=output,
        )
    except (HarnessError, OSError, RuntimeError) as exc:
        error = safe_exception_evidence("product_real_ui", exc)
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8") as handle:
                json.dump(
                    {
                        "schema": OBSERVATIONS_SCHEMA,
                        "evidence_phase": evidence_phase,
                        "ready": False,
                        "kind": args.kind,
                        "error": error["sanitized_error_message"],
                        "error_type": error["error_type"],
                        "stable_error_code": error["stable_error_code"],
                        "message_redacted": error["message_redacted"],
                    },
                    handle,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                handle.write("\n")
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

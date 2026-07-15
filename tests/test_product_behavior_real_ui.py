from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication, QMainWindow, QMessageBox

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
    yield window
    with patch.object(
        QMessageBox,
        "question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        window.close()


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


def test_old_runtime_binding_is_fixed_to_confirmed_2_1_27() -> None:
    with pytest.raises(harness.HarnessError, match="old runtime binding mismatch"):
        harness._runtime_binding(kind="old", runtime_root=ROOT, inventory={})

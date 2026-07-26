from __future__ import annotations

import os
import runpy
import subprocess
import sys
import types
from pathlib import Path

import pytest


def test_velopack_lifecycle_hook_exits_before_app_bootstrap(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    appdata = tmp_path / "appdata"
    env = os.environ.copy()
    env["APPDATA"] = str(appdata)

    proc = subprocess.run(
        [sys.executable, "CostFlow.py", "--veloapp-obsolete", "2.1.21"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    log_text = (appdata / "CostFlow" / "update.log").read_text(encoding="utf-8")
    assert "velopack_hook ignored" in log_text
    assert "--veloapp-obsolete" in log_text


@pytest.mark.parametrize(
    ("activation_result", "expected_events"),
    [
        (True, ["install_requirements", "aumid", "preacquire", "activate"]),
        (
            False,
            [
                "install_requirements",
                "aumid",
                "preacquire",
                "activate",
                "fallback_message",
            ],
        ),
    ],
)
def test_contended_launcher_activates_before_heavy_main_window_import(
    monkeypatch, activation_result, expected_events
):
    repo = Path(__file__).resolve().parents[1]
    events: list[str] = []

    bootstrap = types.ModuleType("costflow.app.bootstrap")
    bootstrap.install_requirements = lambda: events.append("install_requirements")
    bootstrap.dispatch_packaged_mode = lambda _argv: None
    singleton = types.ModuleType("costflow.services.single_instance")
    singleton.set_process_app_user_model_id = lambda: events.append("aumid") or True
    singleton.preacquire_single_instance = lambda _app_id: (
        events.append("preacquire") or (False, 4321)
    )
    singleton.activate_existing_window = lambda _pid: events.append("activate") or activation_result
    singleton.show_existing_instance_message = lambda: events.append("fallback_message")
    heavy = types.ModuleType("costflow.app.main_window")

    def fail_heavy_import(_name):
        events.append("main_window_import")
        raise AssertionError("contended launch imported the heavy desktop module")

    heavy.__getattr__ = fail_heavy_import
    monkeypatch.setitem(sys.modules, "costflow.app.bootstrap", bootstrap)
    monkeypatch.setitem(sys.modules, "costflow.services.single_instance", singleton)
    monkeypatch.setitem(sys.modules, "costflow.app.main_window", heavy)
    monkeypatch.setattr(sys, "argv", [str(repo / "CostFlow.py")])
    monkeypatch.setattr(sys, "platform", "win32")

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(repo / "CostFlow.py", run_name="__main__")

    assert exc_info.value.code == 0
    assert events == expected_events


def test_importing_launcher_does_not_acquire_singleton(monkeypatch):
    repo = Path(__file__).resolve().parents[1]
    events: list[str] = []

    bootstrap = types.ModuleType("costflow.app.bootstrap")
    bootstrap.install_requirements = lambda: events.append("install_requirements")
    bootstrap.dispatch_packaged_mode = lambda _argv: None
    singleton = types.ModuleType("costflow.services.single_instance")
    singleton.preacquire_single_instance = lambda _app_id: events.append("preacquire")
    heavy = types.ModuleType("costflow.app.main_window")
    heavy.MainWindow = object
    heavy.main = lambda: None
    monkeypatch.setitem(sys.modules, "costflow.app.bootstrap", bootstrap)
    monkeypatch.setitem(sys.modules, "costflow.services.single_instance", singleton)
    monkeypatch.setitem(sys.modules, "costflow.app.main_window", heavy)
    monkeypatch.setattr(sys, "platform", "win32")

    namespace = runpy.run_path(repo / "CostFlow.py", run_name="costflow_launcher_test")

    assert namespace["MainWindow"] is object
    assert events == ["install_requirements"]

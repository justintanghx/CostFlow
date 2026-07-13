"""Portable and installed single-instance identity coverage."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import costflow.services.single_instance as single_instance
from costflow.services.single_instance import instance_app_id


def test_instance_app_id_keeps_source_runs_on_installed_identity(monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", False, raising=False)

    assert instance_app_id() == "CostFlow"


def test_instance_app_id_keeps_installed_frozen_app_on_installed_identity(
    monkeypatch, tmp_path: Path
) -> None:
    executable = tmp_path / "CostFlow" / "current" / "CostFlow.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"exe")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))

    assert instance_app_id() == "CostFlow"


def test_instance_app_id_isolates_portable_frozen_extraction(monkeypatch, tmp_path: Path) -> None:
    root = tmp_path / "PortableCostFlow"
    executable = root / "current" / "CostFlow.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"exe")
    (root / ".portable").write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))

    assert instance_app_id() == "CostFlow.Portable"


class _FakeGuard:
    def __init__(self, *, acquired: bool, holder_pid: int | None = None) -> None:
        self.acquired = acquired
        self._holder_pid = holder_pid

    def try_acquire(self) -> bool:
        return self.acquired

    def holder_pid(self) -> int | None:
        return self._holder_pid


def test_preacquired_guard_transfers_to_desktop_main(monkeypatch) -> None:
    guard = _FakeGuard(acquired=True)
    monkeypatch.setattr(single_instance, "_preacquired_guard", None)
    monkeypatch.setattr(single_instance, "instance_app_id", lambda _app_id: "CostFlow.Test")
    monkeypatch.setattr(single_instance, "SingleInstanceGuard", lambda _app_id: guard)

    assert single_instance.preacquire_single_instance() == (True, None)
    assert single_instance.take_preacquired_guard() is guard
    assert single_instance.take_preacquired_guard() is None


def test_failed_preacquire_reports_holder_without_transferring_guard(monkeypatch) -> None:
    guard = _FakeGuard(acquired=False, holder_pid=321)
    monkeypatch.setattr(single_instance, "_preacquired_guard", None)
    monkeypatch.setattr(single_instance, "instance_app_id", lambda _app_id: "CostFlow.Test")
    monkeypatch.setattr(single_instance, "SingleInstanceGuard", lambda _app_id: guard)

    assert single_instance.preacquire_single_instance() == (False, 321)
    assert single_instance.take_preacquired_guard() is None


def test_launcher_preacquires_before_importing_heavy_main_window() -> None:
    launcher = Path(__file__).resolve().parents[1] / "CostFlow.py"
    tree = ast.parse(launcher.read_text(encoding="utf-8"))

    guarded_call = next(
        child
        for node in tree.body
        if isinstance(node, ast.If)
        for child in ast.walk(node)
        if isinstance(child, ast.Call)
        and isinstance(child.func, ast.Name)
        and child.func.id == "_run_single_instance_preflight"
    )
    main_window_import_line = next(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "costflow.app.main_window"
    )

    assert guarded_call.lineno < main_window_import_line

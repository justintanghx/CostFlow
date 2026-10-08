"""Portable and installed single-instance identity coverage."""

from __future__ import annotations

import ast
import ctypes
import sys
from pathlib import Path
from types import SimpleNamespace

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
        if isinstance(node, ast.ImportFrom) and node.module == "costflow.app.main_window"
    )

    assert guarded_call.lineno < main_window_import_line


class _EligibleWindowUser32:
    def IsWindowVisible(self, _hwnd) -> bool:
        return True

    def GetWindowThreadProcessId(self, _hwnd, pid_ref) -> int:
        pid_ref._obj.value = 777
        return 11

    def GetWindowTextLengthW(self, _hwnd) -> int:
        return 10

    def GetWindow(self, _hwnd, _command) -> int:
        return 0


class _ActivationUser32:
    def __init__(self, target: int, foreground: int) -> None:
        self.target = target
        self.foreground = foreground
        self.attached: list[tuple[int, int, bool]] = []

    def IsIconic(self, _hwnd) -> bool:
        return False

    def GetForegroundWindow(self) -> int:
        return self.foreground

    def GetWindowThreadProcessId(self, hwnd, _pid_ref) -> int:
        return 31 if hwnd == self.target else 41

    def AttachThreadInput(self, first, second, attach) -> bool:
        self.attached.append((first, second, bool(attach)))
        return True

    def BringWindowToTop(self, _hwnd) -> bool:
        return True

    def SetForegroundWindow(self, hwnd) -> bool:
        self.foreground = hwnd
        return True

    def SetActiveWindow(self, _hwnd) -> bool:
        return True

    def SetFocus(self, _hwnd) -> bool:
        return True


class _ActivationKernel32:
    def GetCurrentThreadId(self) -> int:
        return 51


def test_ownerless_visible_qt_window_is_eligible_and_activation_verifies_foreground() -> None:
    hwnd = 0x1_0000_0042
    user32 = _EligibleWindowUser32()

    assert single_instance._is_eligible_window(user32, hwnd, 777)

    activation_user32 = _ActivationUser32(target=hwnd, foreground=0x1234)
    assert single_instance._activate_window_handle(activation_user32, _ActivationKernel32(), hwnd)
    assert activation_user32.GetForegroundWindow() == hwnd
    assert (51, 31, True) in activation_user32.attached
    assert (51, 41, True) in activation_user32.attached


def test_explicit_app_user_model_id_uses_declared_velopack_identity(monkeypatch) -> None:
    calls: list[str] = []

    class _Setter:
        def __call__(self, app_id: str) -> int:
            calls.append(app_id)
            return 0

    class _Shell32:
        SetCurrentProcessExplicitAppUserModelID = _Setter()

    host_platform = sys.platform
    platform_double = SimpleNamespace(platform="win32")
    monkeypatch.setattr(single_instance, "sys", platform_double)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: _Shell32(), raising=False)

    assert single_instance.set_process_app_user_model_id()
    assert calls == ["velopack.CostFlow"]
    assert sys.platform == host_platform
    platform_double.platform = "linux"
    calls.clear()
    assert not single_instance.set_process_app_user_model_id()
    assert calls == []

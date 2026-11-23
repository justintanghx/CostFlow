"""Frozen NumPy DLL-search-path regression coverage."""

from __future__ import annotations

import ast
import os
import runpy
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "runtime_hooks" / "pyi_rth_numpy_dll.py"


def test_numpy_runtime_hook_registers_frozen_numpy_libs(monkeypatch, tmp_path: Path) -> None:
    numpy_libs = tmp_path / "numpy.libs"
    numpy_libs.mkdir()
    calls: list[str] = []

    monkeypatch.setenv("PATH", "base")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    handle = object()

    def add_directory(path: str) -> object:
        calls.append(path)
        return handle

    monkeypatch.setattr("os.add_dll_directory", add_directory)

    namespace = runpy.run_path(str(HOOK))

    assert calls == [str(numpy_libs)]
    assert namespace["_NUMPY_DLL_DIRECTORY"] is handle
    assert namespace["os"].environ["PATH"].split(namespace["os"].pathsep)[0] == str(numpy_libs)


def test_numpy_runtime_hook_skips_missing_numpy_libs(monkeypatch, tmp_path: Path) -> None:
    calls: list[str] = []

    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr("os.add_dll_directory", calls.append)

    runpy.run_path(str(HOOK))

    assert calls == []


@pytest.mark.parametrize("profile", ["production", "validation"])
def test_costflow_spec_registers_numpy_runtime_hook(monkeypatch, profile) -> None:
    monkeypatch.setenv("COSTFLOW_BUILD_PROFILE", profile)
    tree = ast.parse((ROOT / "CostFlow.spec").read_text(encoding="utf-8"))
    analysis, = (node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "Analysis")
    hooks, = (kw.value for kw in analysis.keywords if kw.arg == "runtime_hooks")
    registered = eval(compile(ast.Expression(hooks), "CostFlow.spec", "eval"),
                      {"__builtins__": {}, "_os": os})
    expected = ["runtime_hooks/pyi_rth_numpy_dll.py"]
    if profile == "validation":
        expected.insert(0, "runtime_hooks/pyi_rth_validation_profile.py")
    assert registered == expected
    assert all((ROOT / path).is_file() for path in registered)


def test_costflow_spec_excludes_environment_poppler_icu_collision() -> None:
    spec = (ROOT / "CostFlow.spec").read_text(encoding="utf-8")

    assert '_poppler_icu_names = {"icuuc.dll", "icudt78.dll"}' in spec
    assert 'and "poppler" in _os.path.normcase(entry[1]).lower()' in spec
    assert "a.binaries = [" in spec


def _apply_spec_dependency_layout(binaries, datas):
    tree = ast.parse((ROOT / "CostFlow.spec").read_text(encoding="utf-8"))
    assignments = {node.value.func.id: index for index, node in enumerate(tree.body)
                   if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                   and isinstance(node.value.func, ast.Name)}
    layout = ast.Module(body=tree.body[assignments["Analysis"] + 1:assignments["PYZ"]], type_ignores=[])
    analysis = SimpleNamespace(binaries=list(binaries), datas=list(datas))
    exec(compile(layout, str(ROOT / "CostFlow.spec"), "exec"), {"a": analysis, "_os": os})
    return analysis


@pytest.mark.parametrize("prefix", ["pythonwin/", "Pythonwin\\", "PYTHONWIN\\"])
def test_costflow_spec_keeps_published_pythonwin_directory_case(prefix):
    binary = (prefix + "win32ui.pyd", "source/pythonwin/win32ui.pyd", "EXTENSION")
    data = (prefix + "pywin/framework.py", "source/pythonwin/pywin/framework.py", "DATA")
    unrelated = ("other/pythonwin/keep.dll", "source/keep.dll", "BINARY")
    analysis = _apply_spec_dependency_layout([binary, unrelated], [data])

    assert PureWindowsPath(analysis.binaries[0][0]).parts == ("Pythonwin", "win32ui.pyd")
    assert PureWindowsPath(analysis.datas[0][0]).parts == ("Pythonwin", "pywin", "framework.py")
    assert analysis.binaries[0][1:] == binary[1:]
    assert analysis.datas[0][1:] == data[1:]
    assert analysis.binaries[1] == unrelated
    assert len(analysis.binaries) == 2 and len(analysis.datas) == 1


def test_costflow_spec_rejects_colliding_pythonwin_destinations():
    with pytest.raises(ValueError, match="colliding Pythonwin"):
        _apply_spec_dependency_layout(
            [("pythonwin/win32ui.pyd", "first.pyd", "EXTENSION")],
            [("Pythonwin\\WIN32UI.pyd", "second.pyd", "DATA")],
        )

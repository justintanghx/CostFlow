"""Frozen NumPy DLL-search-path regression coverage."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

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


def test_costflow_spec_registers_numpy_runtime_hook() -> None:
    assert 'runtime_hooks=["runtime_hooks/pyi_rth_numpy_dll.py"]' in (
        ROOT / "CostFlow.spec"
    ).read_text(encoding="utf-8")


def test_costflow_spec_excludes_environment_poppler_icu_collision() -> None:
    spec = (ROOT / "CostFlow.spec").read_text(encoding="utf-8")

    assert '_poppler_icu_names = {"icuuc.dll", "icudt78.dll"}' in spec
    assert 'and "poppler" in _os.path.normcase(entry[1]).lower()' in spec
    assert "a.binaries = [" in spec

"""Portable and installed single-instance identity coverage."""

from __future__ import annotations

import sys
from pathlib import Path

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

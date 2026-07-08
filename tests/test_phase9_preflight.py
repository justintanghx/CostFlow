from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_preflight  # noqa: E402


def test_remote_fallback_command_warns_when_local_tool_is_missing(monkeypatch) -> None:
    monkeypatch.setattr(
        phase9_preflight,
        "_check_command",
        lambda _name: phase9_preflight.CheckResult(
            name="command:docker",
            status="fail",
            detail="not found on PATH",
            blocking=True,
        ),
    )

    result = phase9_preflight._check_remote_fallback_command("docker")

    assert result.status == "warn"
    assert result.blocking is False
    assert "remote server tooling" in result.detail


def test_remote_fallback_command_keeps_pass_when_tool_exists(monkeypatch) -> None:
    monkeypatch.setattr(
        phase9_preflight,
        "_check_command",
        lambda _name: phase9_preflight.CheckResult(
            name="command:docker",
            status="pass",
            detail="available on PATH",
            blocking=False,
        ),
    )

    result = phase9_preflight._check_remote_fallback_command("docker")

    assert result.status == "pass"
    assert result.blocking is False
    assert result.detail == "available on PATH"


def test_vm_reference_reports_candidates_when_missing(monkeypatch) -> None:
    monkeypatch.setattr(
        phase9_preflight,
        "_discover_vm_candidates",
        lambda: [r"C:\Users\thuai\VirtualBox VMs\CleanWin11\CleanWin11.vbox"],
    )

    result = phase9_preflight._check_vm_reference({})

    assert result.status == "fail"
    assert result.blocking is True
    assert "discovered candidates" in result.detail
    assert "CleanWin11.vbox" in result.detail

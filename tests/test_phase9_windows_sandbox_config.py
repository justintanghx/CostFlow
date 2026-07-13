from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from phase9_windows_sandbox_config import (  # noqa: E402
    DEFAULT_SANDBOX_EVIDENCE_DIR,
    DEFAULT_SANDBOX_RELEASE_DIR,
    SandboxMappedFolder,
    render_wsb_config,
    write_wsb_config,
)


def test_render_wsb_config_escapes_paths_and_command() -> None:
    text = render_wsb_config(
        mapped_folders=[
            SandboxMappedFolder(
                host_folder=Path(r"C:\A&B\release_out"),
                sandbox_folder=r"C:\Users\WDAGUtilityAccount\Desktop\A&B",
                read_only=False,
            )
        ],
        logon_command=r"cmd /c echo A&B",
    )

    assert "<Configuration>" in text
    assert r"C:\A&amp;B\release_out" in text
    assert r"C:\Users\WDAGUtilityAccount\Desktop\A&amp;B" in text
    assert "cmd /c echo A&amp;B" in text
    assert "<ReadOnly>false</ReadOnly>" in text
    assert "<Networking>Enable</Networking>" in text


def test_write_wsb_config_creates_release_dir_and_file(tmp_path: Path) -> None:
    release_dir = tmp_path / "release_out"
    evidence_dir = tmp_path / "sandbox_evidence"
    output = tmp_path / "CostFlow-Phase9-Clean.wsb"

    written = write_wsb_config(
        output_path=output,
        repo_root=tmp_path,
        release_dir=release_dir,
        evidence_dir=evidence_dir,
    )

    assert written == output
    assert release_dir.is_dir()
    assert evidence_dir.is_dir()
    assert output.is_file()
    script = release_dir / "Phase9-Sandbox-Acceptance.ps1"
    assert script.is_file()
    text = output.read_text(encoding="utf-8")
    assert str(release_dir) in text
    assert str(evidence_dir) in text
    assert DEFAULT_SANDBOX_RELEASE_DIR in text
    assert DEFAULT_SANDBOX_EVIDENCE_DIR in text
    script_text = script.read_text(encoding="utf-8")
    assert "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART" in script_text
    assert "phase9_full_setup_install.log" in script_text
    assert "install-cert.log" in script_text
    assert "phase9_sandbox_script_started.txt" in script_text
    assert "phase9_sandbox_setup_started.txt" in script_text
    assert "WaitForExit(600000)" in script_text
    assert "Start-Sleep -Seconds 90" in script_text
    assert "Get-Process -Name CostFlow" in script_text
    assert "CostFlowWindowProbe" in script_text
    assert "Unhandled exception in script" in script_text
    assert "main_window_visible" in script_text
    assert "failure_dialog_detected" in script_text
    assert "Start-Job -ScriptBlock" in script_text
    assert "probe timed out after 45 seconds" in script_text
    assert "started_by_script" in script_text
    assert "existingProcesses.Count -eq 0" in script_text
    assert "curl.exe" not in script_text
    assert "app_logs" in script_text
    assert "business_api_health" in script_text
    assert "https://api.costflowx.com/business-api/health" in script_text
    assert "ServerCertificateValidationCallback" not in script_text
    assert "https://124.223.205.189:8443" not in script_text
    assert "staging_releases_win_json" in script_text
    assert "phase9_desktop_after_launch.png" in script_text
    assert "ready = (" in script_text


def test_write_wsb_config_rejects_legacy_ip_health_endpoint(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must not use an IP literal"):
        write_wsb_config(
            output_path=tmp_path / "invalid.wsb",
            repo_root=tmp_path,
            release_dir=tmp_path / "release",
            evidence_dir=tmp_path / "evidence",
            business_api_health_url=(
                "https://124.223.205.189:8443/business-api/health"
            ),
        )

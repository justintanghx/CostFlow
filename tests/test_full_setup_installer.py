from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_install_cert_script_logs_and_uses_certutil() -> None:
    text = (ROOT / "velopack_poc" / "InstallCert.ps1").read_text(encoding="utf-8")

    assert "[string]$LogPath" in text
    assert "Write-InstallLog" in text
    assert "certutil.exe -addstore -f" in text
    assert "TrustedPublisher" in text
    assert '"Root"' in text
    assert "exit 0" in text


def test_inno_installers_do_not_block_silent_failure_dialogs() -> None:
    for installer in (
        ROOT / "installer" / "CostFlow-Full-Setup.iss",
        ROOT / "installer" / "CostFlow-Migrate-Setup.iss",
    ):
        text = installer.read_text(encoding="utf-8")
        assert "WizardSilent" in text
        assert "Log('Install step failed:" in text
        assert "install-cert.log" in text
        assert "InstallCert.ps1" in text

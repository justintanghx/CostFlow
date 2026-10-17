from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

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


@pytest.mark.parametrize("failure_guard", ["if not Exec(", "if rc <> 0 then begin"])
def test_inno_old_uninstaller_failure_aborts_before_followup(failure_guard: str) -> None:
    """Static ISS control-flow contract; no Inno interpreter or process execution."""
    source = (ROOT / "installer/CostFlow-Full-Setup.iss").read_text(encoding="utf-8-sig")
    helper = source.split("procedure RunOrAbort(", 1)[1].split("procedure InstallCA();", 1)[0]
    failed = helper.split(failure_guard, 1)[1].split("  end;", 1)[0]
    assert "\n    Abort;\n" in failed
    assert "except" not in helper
    step = source.split("procedure CurStepChanged(", 1)[1].split("function InitializeSetup()", 1)[0]
    install = step.split("else if CurStep = ssPostInstall then begin", 1)[0]
    assert "if CurStep = ssInstall then begin" in install and "except" not in step
    assert "RunOrAbort(unins, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '卸载旧版 CostFlow');" in install
    assert "Exec(" not in install
    ordered = ["RunOrAbort(unins,", "Sleep(3000);", "StopCostFlowRuntime();",
               "ExtractTemporaryFile(", "InstallCA();", "InstallVelopack();"]
    positions = [install.index(call) for call in ordered]
    assert positions == sorted(positions)


def test_inno_old_uninstaller_success_keeps_existing_restart_and_install_flow() -> None:
    source = (ROOT / "installer/CostFlow-Full-Setup.iss").read_text(encoding="utf-8-sig")
    helper = source.split("procedure RunOrAbort(", 1)[1].split("procedure InstallCA();", 1)[0]
    assert "ewWaitUntilTerminated, rc) then begin" in helper
    assert helper.count("if rc <> 0 then begin") == 1 and helper.count("Abort;") == 2
    assert "3010" not in helper and "1641" not in helper
    step = source.split("procedure CurStepChanged(", 1)[1].split("function InitializeSetup()", 1)[0]
    legacy = step.split("if (unins <> '') and FileExists(unins) then begin", 1)[1].split("    end;", 1)[0]
    assert legacy.count("RunOrAbort(") == 1 and "Sleep(3000);" in legacy
    assert "/NORESTART" in legacy and "/RESTARTEXITCODE" not in legacy
    assert "Abort;" not in legacy and "Exit;" not in legacy
    post_install = step.split("else if CurStep = ssPostInstall then begin", 1)[1]
    assert post_install.index("GrantUserWriteAccess(") < post_install.index("WriteMigrationMarker();")
    assert "PrivilegesRequired=admin" in source and "PrivilegesRequiredOverridesAllowed=dialog" in source


@pytest.mark.skipif(sys.platform != "win32", reason="Windows certificate-chain preflight")
@pytest.mark.parametrize("case", ["valid", "wrong_ca", "same_name_wrong_key", "expired"])
def test_signing_ca_preflight_checks_the_real_chain(tmp_path: Path, case: str) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"CostFlow test CA {uuid4()}")])
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def root_certificate(subject: x509.Name, key: rsa.RSAPrivateKey) -> x509.Certificate:
        return (
            x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )

    root = root_certificate(name, root_key)
    signer_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signer = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CostFlow test signer")]))
        .issuer_name(name).public_key(signer_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=2))
        .not_valid_after(now - timedelta(days=1) if case == "expired" else now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CODE_SIGNING]), critical=False)
        .sign(root_key, hashes.SHA256())
    )
    if case in {"wrong_ca", "same_name_wrong_key"}:
        other_name = name if case == "same_name_wrong_key" else x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, "Unrelated test CA")
        ])
        root = root_certificate(other_name, rsa.generate_private_key(public_exponent=65537, key_size=2048))
    ca_path, signer_path = tmp_path / "ca.cer", tmp_path / "signer.cer"
    ca_path.write_bytes(root.public_bytes(serialization.Encoding.DER))
    signer_path.write_bytes(signer.public_bytes(serialization.Encoding.DER))
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(ROOT / "scripts" / "Test-SigningCa.ps1"),
         "-CaCerPath", str(ca_path), "-SignerCerPath", str(signer_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
    )
    if case == "valid":
        assert completed.returncode == 0, completed.stderr
        receipt = json.loads(completed.stdout)
        assert receipt["ready"] is True
        assert receipt["ca_thumbprint"] == root.fingerprint(hashes.SHA1()).hex().upper()
        assert receipt["machine_trust_changed"] is False
    else:
        assert completed.returncode == 2
        assert not completed.stdout.strip()
        # PowerShell's host formatting can wrap in the middle of a word when
        # the absolute script path consumes most of the diagnostic line.
        assert "certificatechain" in "".join(completed.stderr.split())

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_signed_build_manifest(release_dir: Path) -> Path:
    release_dir.mkdir(parents=True, exist_ok=True)
    setup = release_dir / "CostFlow-win-Setup.exe"
    portable = release_dir / "CostFlow-win-Portable.zip"
    package = release_dir / "CostFlow-2.2.2-full.nupkg"
    feed = release_dir / "releases.win.json"
    setup.write_bytes(b"signed setup")
    package.write_bytes(b"full package")
    feed.write_text(
        json.dumps(
            {
                "Assets": [
                    {
                        "PackageId": "CostFlow",
                        "Version": "2.2.2",
                        "Type": "Full",
                        "FileName": package.name,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with zipfile.ZipFile(portable, "w") as archive:
        archive.writestr(".portable", b"")
        archive.writestr("current/CostFlow.exe", b"signed portable exe")

    manifest = release_dir / "signed-build-2.2.2.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": "costflow.signed_build.v1",
                "release_version": "2.2.2",
                "binding": {
                    "commit": "a" * 40,
                    "tree": "b" * 40,
                    "source_archive_sha256": "c" * 64,
                },
                "signer_thumbprint": "D" * 40,
                "production_feed_url": (
                    "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
                    "costflow/velopack/releases.win.json"
                ),
                "artifacts": [
                    {"label": "setup", "path": setup.name, "sha256": _sha256(setup)},
                    {
                        "label": "portable_zip",
                        "path": portable.name,
                        "sha256": _sha256(portable),
                    },
                    {
                        "label": "full_nupkg",
                        "path": package.name,
                        "sha256": _sha256(package),
                    },
                    {"label": "feed", "path": feed.name, "sha256": _sha256(feed)},
                    {
                        "label": "portable_exe",
                        "path": f"{portable.name}::current/CostFlow.exe",
                        "sha256": hashlib.sha256(b"signed portable exe").hexdigest(),
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return manifest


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
    manifest = _write_signed_build_manifest(release_dir)

    written = write_wsb_config(
        output_path=output,
        repo_root=tmp_path,
        release_dir=release_dir,
        evidence_dir=evidence_dir,
        signed_build_manifest=manifest,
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
    assert "--silent" in script_text
    assert "signed-build-2.2.2.json" in script_text
    assert _sha256(manifest).upper() in script_text
    assert "costflow.signed_build.v1" in script_text
    assert "2.2.2" in script_text
    assert "Assert-FileHash" in script_text
    assert "Get-AuthenticodeSignature" in script_text
    assert "DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD" in script_text
    assert "phase9_sandbox_script_started.txt" in script_text
    assert "phase9_sandbox_setup_started.txt" in script_text
    assert "WaitForExit(600000)" in script_text
    assert "SELFTEST_OK" in script_text
    assert "numpy" in script_text
    assert "pandas" in script_text
    assert "Start-Process notepad.exe" in script_text
    assert "second_launch" in script_text
    assert "minimize_restore" in script_text
    assert "taskbar" in script_text
    assert "Appid: velopack.CostFlow" in script_text
    assert "splash" in script_text
    assert "login_or_main" in script_text
    assert "Get-Process -Name CostFlow" in script_text
    assert "CostFlowWindowProbe" in script_text
    assert "Unhandled exception" in script_text
    assert "zero_error_dialogs" in script_text
    assert "curl.exe" not in script_text
    assert "business_api_health" in script_text
    assert "https://api.costflowx.com/business-api/health" in script_text
    assert "ServerCertificateValidationCallback" not in script_text
    assert "https://124.223.205.189:8443" not in script_text
    assert "production_releases_win_json" in script_text
    assert (
        "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
        "costflow/velopack/releases.win.json"
    ) in script_text
    assert "phase9-staging" not in script_text
    assert "CostFlow-Full-Setup-2.2.0.exe" not in script_text
    assert "phase9_desktop_after_launch.png" in script_text
    assert "ready = (" in script_text


def test_write_wsb_config_rejects_legacy_ip_health_endpoint(tmp_path: Path) -> None:
    release_dir = tmp_path / "release"
    manifest = _write_signed_build_manifest(release_dir)
    with pytest.raises(ValueError, match="must not use an IP literal"):
        write_wsb_config(
            output_path=tmp_path / "invalid.wsb",
            repo_root=tmp_path,
            release_dir=release_dir,
            evidence_dir=tmp_path / "evidence",
            signed_build_manifest=manifest,
            business_api_health_url=(
                "https://124.223.205.189:8443/business-api/health"
            ),
        )


def test_write_wsb_config_rejects_changed_signed_build_artifact(tmp_path: Path) -> None:
    release_dir = tmp_path / "release"
    manifest = _write_signed_build_manifest(release_dir)
    (release_dir / "CostFlow-win-Setup.exe").write_bytes(b"changed after manifest")

    with pytest.raises(ValueError, match="setup SHA-256 mismatch"):
        write_wsb_config(
            output_path=tmp_path / "invalid.wsb",
            release_dir=release_dir,
            evidence_dir=tmp_path / "evidence",
            signed_build_manifest=manifest,
        )

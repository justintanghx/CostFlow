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
    SIGNED_GUI_REQUIRED_MATRIX,
    SandboxMappedFolder,
    render_wsb_config,
    write_host_acceptance_script,
    write_wsb_config,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_signed_build_manifest(release_dir: Path) -> Path:
    release_dir.mkdir(parents=True, exist_ok=True)
    setup = release_dir / "CostFlow-win-Setup.exe"
    portable = release_dir / "CostFlow-win-Portable.zip"
    package = release_dir / "CostFlow-2.2.2-full.nupkg"
    full_setup = release_dir / "CostFlow-Full-Setup-2.2.2.exe"
    feed = release_dir / "releases.win.json"
    setup.write_bytes(b"signed setup")
    package.write_bytes(b"full package")
    full_setup.write_bytes(b"signed full setup")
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

    operation = release_dir / "signed-gui-operation.json"
    operation.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_entry_inventory.v1",
                "binding": {"commit": "a" * 40, "tree": "b" * 40},
                "operations": [],
                "not_applicable_operations": [],
                "scan_errors": [],
                "ready": True,
            }
        ),
        encoding="utf-8",
    )
    fixture = release_dir / "signed-gui-fixture.json"
    fixture_rows = []
    import_types = {
        "source_speed_lark",
        "source_payment_lark",
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
        "worker_roster",
    }
    identities = [
        *((import_type, "") for import_type in sorted(import_types)),
        ("source_ramp", "construction_ramp"),
        ("source_ramp", "other_ramp"),
    ]
    for import_type, form_key in identities:
        path = release_dir / f"fixture-{import_type}-{form_key or 'default'}.csv"
        path.write_text(f"{import_type},{form_key}\n", encoding="utf-8")
        row = {
            "import_type": import_type,
            "file": path.name,
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
        if form_key:
            row["form_key"] = form_key
        fixture_rows.append(row)
    fixture.write_text(
        json.dumps(
            {
                "schema": "fixture.v1",
                "signed_gui_import_fixtures": fixture_rows,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    runtime = release_dir / "signed-gui-runtime.json"
    runtime.write_text(
        json.dumps(
            {
                "schema": "costflow.product_behavior_runtime_required.v1",
                "ready": True,
                "errors": [],
                "inputs": {
                    "current_entry_inventory": {
                        "path": str(operation.resolve()),
                        "size": operation.stat().st_size,
                        "sha256": _sha256(operation),
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": "C:/immutable/source.tar",
        "source_archive_sha256": "c" * 64,
        "migration_ledger_hash": "e" * 64,
        "canonical_snapshot_sha256": "f" * 64,
        "fixture_manifest_sha256": "5" * 64,
        "runtime_manifest_sha256": "6" * 64,
        "oracle_profile_hash": "3" * 64,
        "database_fingerprint": "4" * 64,
    }
    candidate = release_dir / "signed-gui-candidate.json"
    candidate.write_text(
        json.dumps(
            {
                "schema": "costflow.product_candidate_behavior.report.v1",
                "evidence_type": "candidate_behavior",
                "status": "GREEN",
                "candidate_behavior_ready": True,
                "release_binding": binding,
                "signed_gui_input_binding": {
                    "candidate_fixture": {
                        "path": str(fixture.resolve()),
                        "size": fixture.stat().st_size,
                        "sha256": _sha256(fixture),
                    },
                    "runtime_required_manifest": {
                        "path": str(runtime.resolve()),
                        "size": runtime.stat().st_size,
                        "sha256": _sha256(runtime),
                    },
                    "operation_manifest": {
                        "path": str(operation.resolve()),
                        "size": operation.stat().st_size,
                        "sha256": _sha256(operation),
                    },
                },
                "signed_gui_action_manifest": {"schema": "test-only"},
            }
        ),
        encoding="utf-8",
    )
    manifest = release_dir / "signed-build-2.2.2.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": "costflow.signed_build.v1",
                "release_version": "2.2.2",
                "binding": binding,
                "signer_thumbprint": "D" * 40,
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
                    {
                        "label": "full_setup",
                        "path": full_setup.name,
                        "sha256": _sha256(full_setup),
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


def _signed_gui_inputs(release_dir: Path) -> dict[str, Path]:
    return {
        "candidate_behavior": release_dir / "signed-gui-candidate.json",
        "fixture_manifest": release_dir / "signed-gui-fixture.json",
        "runtime_manifest": release_dir / "signed-gui-runtime.json",
        "operation_manifest": release_dir / "signed-gui-operation.json",
    }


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
        **_signed_gui_inputs(release_dir),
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
    assert "/VERYSILENT" in script_text
    assert "$byLabel['full_setup'].path" in script_text
    assert "signed-build-2.2.2.json" in script_text
    assert _sha256(manifest).upper() in script_text
    assert "costflow.signed_build.v1" in script_text
    assert "2.2.2" in script_text
    for field in (
        "release_version",
        "source_archive_path",
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    ):
        assert field in script_text
    assert "evidence_type = 'signed_gui_acceptance'" in script_text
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
    assert "[CostFlowWindowProbe]::ProcessId($mainHwnd)" in script_text
    assert "Get-Process -Id $actualPid -ErrorAction Stop" in script_text
    assert "$actualProcess.Path" in script_text
    assert "launched_image = [ordered]@" in script_text
    assert "path_matches_installed=$actualImagePathMatchesInstall" in script_text
    assert "hash_matches_signed_manifest=$actualImageHashMatchesManifest" in script_text
    assert "signature_valid=$actualImageSignatureValid" in script_text
    assert "$actualImageHashMatchesManifest -and $actualImageSignatureValid" in script_text
    assert "Unhandled exception" in script_text
    assert "zero_error_dialogs" in script_text
    assert "curl.exe" not in script_text
    assert "business_api_health" in script_text
    assert "http://127.0.0.1:18080/business-api/health" in script_text
    assert "--signed-gui-acceptance" in script_text
    assert "signed_gui_process_receipt_" in script_text
    assert "import_fixtures = $signedGuiImportFixtures" in script_text
    assert "RandomNumberGenerator" in script_text
    assert "Get-CanonicalSha256" in script_text
    assert "signed GUI action receipt is invalid or duplicated" in script_text
    assert "process_receipt = $processReceiptDescriptor" in script_text
    assert "api.costflowx.com" not in script_text
    assert "ServerCertificateValidationCallback" not in script_text
    assert "https://124.223.205.189:8443" not in script_text
    assert "production_releases_win_json" not in script_text
    assert "costflow-1443255891.cos.ap-shanghai.myqcloud.com" not in script_text
    assert "feed_version" not in script_text
    for field in SIGNED_GUI_REQUIRED_MATRIX:
        assert f"{field} =" in script_text
    assert "high_risk_matrix=$highRiskMatrix" in script_text
    assert "startup_elapsed_ms=$startupElapsedMs" in script_text
    assert "New-Object System.Text.UTF8Encoding($false)" in script_text
    assert "Write-Utf8NoBom $resultPath $resultJson" in script_text
    assert "Set-Content -LiteralPath $resultPath -Encoding UTF8" not in script_text
    assert "phase9-staging" not in script_text
    assert "CostFlow-Full-Setup-2.2.0.exe" not in script_text
    assert "phase9_desktop_after_launch.png" in script_text
    assert "ready = (" in script_text

    host_script = write_host_acceptance_script(
        output_path=tmp_path / "Phase8-Host-Acceptance.ps1",
        release_dir=release_dir,
        evidence_dir=tmp_path / "host_evidence",
        install_dir=tmp_path / "host_install",
        signed_build_manifest=manifest,
        **_signed_gui_inputs(release_dir),
    )
    host_text = host_script.read_text(encoding="utf-8")
    assert str(release_dir.resolve()) in host_text
    assert str((tmp_path / "host_evidence").resolve()) in host_text
    assert "/DIR=" + str((tmp_path / "host_install").resolve()) in host_text
    assert "Join-Path $installRoot 'current\\CostFlow.exe'" in host_text


def test_write_wsb_config_rejects_non_loopback_health_endpoint(tmp_path: Path) -> None:
    release_dir = tmp_path / "release"
    manifest = _write_signed_build_manifest(release_dir)
    with pytest.raises(ValueError, match="explicit loopback URL"):
        write_wsb_config(
            output_path=tmp_path / "invalid.wsb",
            repo_root=tmp_path,
            release_dir=release_dir,
            evidence_dir=tmp_path / "evidence",
            signed_build_manifest=manifest,
            business_api_health_url=("https://124.223.205.189:8443/business-api/health"),
            **_signed_gui_inputs(release_dir),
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
            **_signed_gui_inputs(release_dir),
        )

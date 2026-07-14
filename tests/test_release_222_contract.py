from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_promotion_module():
    path = ROOT / "scripts" / "release_promotion_manifest.py"
    spec = importlib.util.spec_from_file_location("release_promotion_manifest", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_ps1_runs_one_no_maxfail_eight_worker_suite() -> None:
    text = (ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8-sig")

    pytest_lines = [line.strip() for line in text.splitlines() if "python -m pytest" in line]

    assert pytest_lines == ["python -m pytest -n 8 --dist loadfile -q --junit-xml=$pytestReport"]
    assert "maxfail" not in text.lower()


def test_promotion_manifest_requires_feed_last_and_hashes_every_asset(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    release_dir.mkdir()
    for name, payload in {
        "CostFlow-2.2.2-full.nupkg": b"package",
        "CostFlow-win-Setup.exe": b"setup",
        "CostFlow-win-Portable.zip": b"portable",
        "RELEASES": b"legacy-feed",
        "assets.win.json": json.dumps(
            [
                {"RelativeFileName": "CostFlow-win-Setup.exe", "Type": "Installer"},
                {"RelativeFileName": "CostFlow-2.2.2-full.nupkg", "Type": "Full"},
                {"RelativeFileName": "CostFlow-win-Portable.zip", "Type": "Portable"},
            ]
        ).encode(),
        "releases.win.json": json.dumps(
            {
                "Assets": [
                    {
                        "PackageId": "CostFlow",
                        "Version": "2.2.2",
                        "Type": "Full",
                        "FileName": "CostFlow-2.2.2-full.nupkg",
                    }
                ]
            }
        ).encode(),
    }.items():
        (release_dir / name).write_bytes(payload)

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
    )

    assert manifest["ready"] is True
    assert manifest["upload_order"][-1] == "releases.win.json"
    assert len(manifest["assets"]) == 6
    assert all(item["size"] > 0 and len(item["sha256"]) == 64 for item in manifest["assets"])
    assert manifest["source"]["commit"] == "f" * 40


def test_promotion_manifest_rejects_metadata_that_references_missing_asset(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    release_dir.mkdir()
    for name, payload in {
        "CostFlow-2.2.2-full.nupkg": b"package",
        "CostFlow-win-Setup.exe": b"setup",
        "CostFlow-win-Portable.zip": b"portable",
        "RELEASES": b"legacy-feed",
        "assets.win.json": b'[{"RelativeFileName":"missing.exe","Type":"Installer"}]',
        "releases.win.json": b'{"Assets":[]}',
    }.items():
        (release_dir / name).write_bytes(payload)

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
    )

    assert manifest["ready"] is False
    assert "metadata references missing release asset: missing.exe" in manifest["issues"]


def test_promotion_rejects_manifest_if_feed_is_not_last(tmp_path: Path) -> None:
    module = _load_promotion_module()
    payload = {
        "ready": True,
        "release_dir": str(tmp_path),
        "upload_order": ["releases.win.json", "asset.nupkg"],
        "assets": [],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="feed must be the final upload"):
        module.load_promotion_manifest(path)


def test_optional_full_setup_has_a_distinct_promotion_role() -> None:
    module = _load_promotion_module()

    assert module._asset_role(Path("CostFlow-win-Setup.exe"), version="2.2.2") == "setup"
    assert (
        module._asset_role(Path("CostFlow-Full-Setup-2.2.2.exe"), version="2.2.2") == "full_setup"
    )


def test_release_script_never_mutates_committed_version() -> None:
    text = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")

    assert "WriteAllText" not in text
    assert "__version__ =" not in text
    assert "release_promotion_manifest.py" in text
    assert "git status --porcelain" in text
    assert "--untracked-files=no" not in text
    assert "git rev-parse 'HEAD^{tree}'" in text
    assert 'Join-Path $portableStage ".portable"' in text
    assert "Compress-Archive -LiteralPath $portableInputs" in text
    assert "$fullSetupSignature" in text


def test_tracked_attestation_uses_external_terminal_identity_binding() -> None:
    text = (ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_PLAN_ATTESTATION.md").read_text(
        encoding="utf-8"
    )

    assert "Final commit: `unbound`" not in text
    assert "annotated `v2.2.2` tag" in text
    assert "immutable promotion manifest" in text
    assert "does not attempt to contain the SHA-1" in text
    assert "all resolve to the same final commit" in text

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_same_version_update_strategy as mod  # noqa: E402


def _write_json(path: Path, payload: dict) -> None:
    import json

    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_base_artifacts(tmp_path: Path) -> None:
    nupkg = tmp_path / "CostFlow-2.2.0-full.nupkg"
    nupkg.write_bytes(b"fixed package")
    _write_json(
        tmp_path / "phase9_velopack_official_download_verify_20260708T000000Z.json",
        {
            "ready": True,
            "official_promote": True,
            "downloaded": {"sha256": "ABC", "length": 123},
            "expected": {"sha256": "ABC", "length": 123},
        },
    )
    _write_json(
        tmp_path / "phase9_local_fixed_220_installed_hash_vs_nupkg_20260708T000000Z.json",
        {
            "installed": "C:/Users/example/AppData/Local/CostFlow/current/CostFlow.exe",
            "installed_sha256": "DEADBEEF",
            "nupkg": str(nupkg),
            "nupkg_costflow_exe": [{"path": "CostFlow.exe", "sha256": "DEADBEEF"}],
        },
    )


def test_collect_strategy_evidence_requires_real_upgrade_and_overwrite_artifacts(
    tmp_path: Path,
) -> None:
    _write_base_artifacts(tmp_path)

    payload = mod.collect_strategy_evidence(tmp_path)

    assert payload["ready"] is False
    assert payload["official_feed_package_verified"] is True
    assert payload["fixed_hash_visible_or_diagnostic"] is True
    assert payload["old_version_upgrade_verified"] is False
    assert payload["same_version_overwrite_verified"] is False
    assert "old-version upgrade evidence is missing" in payload["blocking_failures"]
    assert (
        "same-version 2.2.0 overwrite/full-setup evidence is missing"
        in payload["blocking_failures"]
    )


def test_collect_strategy_evidence_passes_with_explicit_flow_artifacts(tmp_path: Path) -> None:
    _write_base_artifacts(tmp_path)
    _write_json(tmp_path / "phase9_old_version_upgrade_20260708T000000Z.json", {"ready": True})
    _write_json(
        tmp_path / "phase9_same_version_overwrite_20260708T000000Z.json",
        {"same_version_overwrite_verified": True},
    )

    payload = mod.collect_strategy_evidence(tmp_path)

    assert payload["ready"] is True
    assert payload["old_version_upgrade_verified"] is True
    assert payload["same_version_overwrite_verified"] is True
    assert payload["fixed_hash_visible_or_diagnostic"] is True
    assert payload["blocking_failures"] == []


def test_collect_strategy_evidence_rejects_installed_hash_mismatch(tmp_path: Path) -> None:
    _write_base_artifacts(tmp_path)
    _write_json(tmp_path / "phase9_old_version_upgrade_20260708T000000Z.json", {"ready": True})
    _write_json(tmp_path / "phase9_same_version_overwrite_20260708T000000Z.json", {"ready": True})
    hash_artifact = (
        tmp_path / "phase9_local_fixed_220_installed_hash_vs_nupkg_20260708T000000Z.json"
    )
    _write_json(
        hash_artifact,
        {
            "installed_sha256": "BAD",
            "nupkg_costflow_exe": [{"path": "CostFlow.exe", "sha256": "GOOD"}],
        },
    )

    payload = mod.collect_strategy_evidence(tmp_path)

    assert payload["ready"] is False
    assert payload["fixed_hash_visible_or_diagnostic"] is False
    assert (
        "fixed build hash is not visible through installed-vs-nupkg diagnostics"
        in payload["blocking_failures"]
    )

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_release_reproducibility as mod  # noqa: E402


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_official(path: Path) -> None:
    _write_json(
        path / "phase9_velopack_official_download_verify_20260708T000000Z.json",
        {
            "ready": True,
            "official_promote": True,
            "downloaded": {
                "name": "CostFlow-2.2.0-full.nupkg",
                "sha256": "ABC",
                "length": 123,
            },
            "expected": {
                "name": "CostFlow-2.2.0-full.nupkg",
                "sha256": "ABC",
                "length": 123,
            },
        },
    )


def test_reproducibility_fails_without_release_provenance(tmp_path: Path, monkeypatch) -> None:
    _write_official(tmp_path)
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )

    payload = mod.collect_reproducibility_evidence(tmp_path)

    assert payload["ready"] is False
    assert payload["checks"]["official_package_verified"] is True
    assert payload["checks"]["provenance_present"] is False
    assert "release provenance artifact is missing" in payload["blocking_failures"]


def test_reproducibility_passes_when_commit_tag_and_package_match(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _write_official(tmp_path)
    _write_json(
        tmp_path / "phase9_release_provenance_20260708T000000Z.json",
        {
            "source_commit": "commit-a",
            "release_tag": "v2.2.0-phase9",
            "package_name": "CostFlow-2.2.0-full.nupkg",
            "package_sha256": "ABC",
            "package_length": 123,
            "git_status_clean": True,
        },
    )
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_tag_commit", lambda tag: "commit-a")

    payload = mod.collect_reproducibility_evidence(tmp_path)

    assert payload["ready"] is True
    assert payload["blocking_failures"] == []


def test_reproducibility_fails_when_provenance_commit_is_not_current_head(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _write_official(tmp_path)
    _write_json(
        tmp_path / "phase9_release_provenance_20260708T000000Z.json",
        {
            "source_commit": "old-commit",
            "release_tag": "v2.2.0-phase9",
            "package_name": "CostFlow-2.2.0-full.nupkg",
            "package_sha256": "ABC",
            "package_length": 123,
            "git_status_clean": True,
        },
    )
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "new-commit", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_tag_commit", lambda tag: "old-commit")

    payload = mod.collect_reproducibility_evidence(tmp_path)

    assert payload["ready"] is False
    assert "release provenance commit does not match current HEAD" in payload["blocking_failures"]


def test_reproducibility_fails_when_provenance_length_is_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _write_official(tmp_path)
    _write_json(
        tmp_path / "phase9_release_provenance_20260708T000000Z.json",
        {
            "source_commit": "commit-a",
            "release_tag": "v2.2.0-phase9",
            "package_name": "CostFlow-2.2.0-full.nupkg",
            "package_sha256": "ABC",
            "git_status_clean": True,
        },
    )
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_tag_commit", lambda tag: "commit-a")

    payload = mod.collect_reproducibility_evidence(tmp_path)

    assert payload["ready"] is False
    assert (
        "release provenance package length does not match official package"
        in payload["blocking_failures"]
    )

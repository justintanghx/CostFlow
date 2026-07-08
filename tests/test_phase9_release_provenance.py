from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_release_provenance as mod  # noqa: E402


def test_release_provenance_passes_for_clean_commit_tag_and_package(
    tmp_path: Path,
    monkeypatch,
) -> None:
    package = tmp_path / "CostFlow-2.2.0-full.nupkg"
    package.write_bytes(b"fixed-build")
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_git_or_empty", lambda args: "commit-a")

    payload = mod.collect_release_provenance(package, release_tag="v2.2.0-phase9")

    assert payload["ready"] is True
    assert payload["source_commit"] == "commit-a"
    assert payload["release_tag_commit"] == "commit-a"
    assert payload["package_name"] == "CostFlow-2.2.0-full.nupkg"
    assert payload["package_sha256"]
    assert payload["blocking_failures"] == []


def test_release_provenance_fails_when_worktree_is_dirty(
    tmp_path: Path,
    monkeypatch,
) -> None:
    package = tmp_path / "CostFlow-2.2.0-full.nupkg"
    package.write_bytes(b"fixed-build")
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {
            "head": "commit-a",
            "status_short_tracked": " M costflow/app/main_window.py",
            "tracked_clean": False,
        },
    )
    monkeypatch.setattr(mod, "_git_or_empty", lambda args: "commit-a")

    payload = mod.collect_release_provenance(package, release_tag="v2.2.0-phase9")

    assert payload["ready"] is False
    assert "tracked working tree is dirty" in payload["blocking_failures"]


def test_release_provenance_fails_when_tag_points_elsewhere(
    tmp_path: Path,
    monkeypatch,
) -> None:
    package = tmp_path / "CostFlow-2.2.0-full.nupkg"
    package.write_bytes(b"fixed-build")
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_git_or_empty", lambda args: "old-commit")

    payload = mod.collect_release_provenance(package, release_tag="v2.2.0-phase9")

    assert payload["ready"] is False
    assert "release tag does not point to current HEAD" in payload["blocking_failures"]


def test_release_provenance_fails_when_package_is_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_git_or_empty", lambda args: "commit-a")

    payload = mod.collect_release_provenance(
        tmp_path / "CostFlow-2.2.0-full.nupkg",
        release_tag="v2.2.0-phase9",
    )

    assert payload["ready"] is False
    assert "package file is missing" in payload["blocking_failures"]
    assert payload["package_sha256"] == ""


def test_release_provenance_cli_writes_artifact(tmp_path: Path, monkeypatch) -> None:
    package = tmp_path / "CostFlow-2.2.0-full.nupkg"
    package.write_bytes(b"fixed-build")
    out = tmp_path / "provenance.json"
    monkeypatch.setattr(
        mod,
        "_current_git_state",
        lambda: {"head": "commit-a", "status_short_tracked": "", "tracked_clean": True},
    )
    monkeypatch.setattr(mod, "_git_or_empty", lambda args: "commit-a")

    exit_code = mod.main(
        [
            "--package",
            str(package),
            "--release-tag",
            "v2.2.0-phase9",
            "--json-out",
            str(out),
        ]
    )
    payload = json.loads(out.read_text(encoding="utf-8"))

    assert exit_code == 0
    assert payload["ready"] is True
    assert payload["package_length"] == len(b"fixed-build")

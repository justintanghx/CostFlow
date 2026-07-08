"""Check whether the promoted Phase 9 release is reproducible from Git.

This script is read-only and fail-closed. A promoted package is not considered
reproducible unless a release provenance artifact ties the package hash to a
clean Git commit and a release tag.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARTIFACT_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover" / "artifacts"


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _latest_file(base: Path, pattern: str) -> Path | None:
    matches = sorted(base.glob(pattern), key=lambda item: item.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def _git(args: list[str]) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _current_git_state() -> dict[str, Any]:
    head = _git(["rev-parse", "HEAD"])
    status = _git(["status", "--short", "--untracked-files=no"])
    return {
        "head": head,
        "status_short_tracked": status,
        "tracked_clean": status == "",
    }


def _official_package(artifact_dir: Path) -> dict[str, Any]:
    path = _latest_file(artifact_dir, "phase9_velopack_official_download_verify_*.json")
    if path is None:
        return {"path": None, "verified": False, "reason": "missing official download artifact"}
    payload = _read_json(path)
    downloaded = payload.get("downloaded") or {}
    expected = payload.get("expected") or {}
    verified = (
        payload.get("ready") is True
        and payload.get("official_promote") is True
        and downloaded.get("sha256")
        and downloaded.get("sha256") == expected.get("sha256")
        and downloaded.get("length") == expected.get("length")
    )
    return {
        "path": str(path),
        "verified": bool(verified),
        "name": downloaded.get("name") or expected.get("name") or "",
        "sha256": str(downloaded.get("sha256") or expected.get("sha256") or "").upper(),
        "length": downloaded.get("length") or expected.get("length"),
        "reason": "" if verified else "official download artifact is incomplete",
    }


def _provenance(artifact_dir: Path) -> dict[str, Any]:
    path = _latest_file(artifact_dir, "phase9_release_provenance_*.json")
    if path is None:
        return {"path": None, "present": False, "payload": None}
    payload = _read_json(path)
    return {"path": str(path), "present": True, "payload": payload}


def _tag_commit(tag: str) -> str:
    if not tag:
        return ""
    try:
        return _git(["rev-list", "-n", "1", tag])
    except subprocess.CalledProcessError:
        return ""


def collect_reproducibility_evidence(artifact_dir: Path) -> dict[str, Any]:
    git_state = _current_git_state()
    official = _official_package(artifact_dir)
    provenance = _provenance(artifact_dir)
    provenance_payload = provenance.get("payload") or {}

    source_commit = str(provenance_payload.get("source_commit") or "").strip()
    release_tag = str(provenance_payload.get("release_tag") or "").strip()
    package_sha256 = str(provenance_payload.get("package_sha256") or "").upper()
    package_name = str(provenance_payload.get("package_name") or "")
    package_length = provenance_payload.get("package_length")
    provenance_clean = provenance_payload.get("git_status_clean") is True
    tag_commit = _tag_commit(release_tag)

    checks = {
        "tracked_worktree_clean": git_state["tracked_clean"],
        "official_package_verified": official["verified"],
        "provenance_present": provenance["present"],
        "provenance_git_clean": provenance_clean,
        "provenance_commit_matches_head": bool(source_commit and source_commit == git_state["head"]),
        "provenance_package_matches_official": bool(
            package_sha256 and package_sha256 == official.get("sha256")
        ),
        "provenance_package_name_matches_official": bool(
            package_name and package_name == official.get("name")
        ),
        "provenance_package_length_matches_official": bool(
            package_length and package_length == official.get("length")
        ),
        "release_tag_points_to_commit": bool(release_tag and tag_commit == source_commit),
    }

    blocking_failures: list[str] = []
    if not checks["tracked_worktree_clean"]:
        blocking_failures.append("tracked working tree is dirty")
    if not checks["official_package_verified"]:
        blocking_failures.append("official package download/hash evidence is missing or incomplete")
    if not checks["provenance_present"]:
        blocking_failures.append("release provenance artifact is missing")
    if provenance["present"] and not checks["provenance_git_clean"]:
        blocking_failures.append("release provenance does not prove a clean source checkout")
    if provenance["present"] and not checks["provenance_commit_matches_head"]:
        blocking_failures.append("release provenance commit does not match current HEAD")
    if provenance["present"] and not checks["provenance_package_matches_official"]:
        blocking_failures.append("release provenance package hash does not match official package")
    if provenance["present"] and not checks["provenance_package_name_matches_official"]:
        blocking_failures.append("release provenance package name does not match official package")
    if provenance["present"] and not checks["provenance_package_length_matches_official"]:
        blocking_failures.append("release provenance package length does not match official package")
    if provenance["present"] and not checks["release_tag_points_to_commit"]:
        blocking_failures.append("release tag is missing or does not point to the provenance commit")

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": not blocking_failures,
        "git": git_state,
        "official_package": official,
        "provenance": provenance,
        "release_tag_commit": tag_commit,
        "checks": checks,
        "blocking_failures": blocking_failures,
        "first_principles_standard": (
            "Every binary shipped to users must be reproducible from one explicit, "
            "clean Git commit and a release tag, with package hashes recorded in "
            "the cutover evidence."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--timestamp", default=_utc_stamp())
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)

    payload = collect_reproducibility_evidence(args.artifact_dir)
    out = args.json_out or args.artifact_dir / f"phase9_release_reproducibility_{args.timestamp}.json"
    _write_json(out, payload)
    print(out)
    return 0 if payload["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

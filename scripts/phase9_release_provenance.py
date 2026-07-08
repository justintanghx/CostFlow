"""Generate Phase 9 release provenance for a locally built package.

The script is local-only. It does not build, tag, upload, or promote a release.
It records whether the provided package can be tied to the current clean Git
commit and a release tag that points at that commit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARTIFACT_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover" / "artifacts"


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _git(args: list[str]) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _git_or_empty(args: list[str]) -> str:
    try:
        return _git(args)
    except subprocess.CalledProcessError:
        return ""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _current_git_state() -> dict[str, Any]:
    head = _git(["rev-parse", "HEAD"])
    status = _git(["status", "--short", "--untracked-files=no"])
    return {
        "head": head,
        "status_short_tracked": status,
        "tracked_clean": status == "",
    }


def collect_release_provenance(package_path: Path, *, release_tag: str) -> dict[str, Any]:
    git_state = _current_git_state()
    package = package_path.resolve()
    package_exists = package.is_file()
    tag_commit = _git_or_empty(["rev-list", "-n", "1", release_tag])

    blocking_failures: list[str] = []
    if not package_exists:
        blocking_failures.append("package file is missing")
    if not git_state["tracked_clean"]:
        blocking_failures.append("tracked working tree is dirty")
    if not release_tag.strip():
        blocking_failures.append("release tag is missing")
    elif not tag_commit:
        blocking_failures.append("release tag does not exist")
    elif tag_commit != git_state["head"]:
        blocking_failures.append("release tag does not point to current HEAD")

    package_sha256 = _sha256(package) if package_exists else ""
    package_length = package.stat().st_size if package_exists else 0

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": not blocking_failures,
        "source_commit": git_state["head"],
        "release_tag": release_tag,
        "release_tag_commit": tag_commit,
        "git_status_clean": git_state["tracked_clean"],
        "git_status_short_tracked": git_state["status_short_tracked"],
        "package_path": str(package),
        "package_name": package.name,
        "package_sha256": package_sha256,
        "package_length": package_length,
        "blocking_failures": blocking_failures,
        "first_principles_standard": (
            "A shipped binary is releasable only when its hash is tied to one "
            "clean source commit and a release tag that points to that commit."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--timestamp", default=_utc_stamp())
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)

    payload = collect_release_provenance(args.package, release_tag=args.release_tag)
    out = args.json_out or args.artifact_dir / f"phase9_release_provenance_{args.timestamp}.json"
    _write_json(out, payload)
    print(out)
    return 0 if payload["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

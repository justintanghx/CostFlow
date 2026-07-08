"""Summarize Phase 9 same-version 2.2.0 update/overwrite evidence.

The script is read-only. It is intentionally fail-closed: the official feed and
installed fixed hash can prove package identity, but old-version upgrade and
same-version overwrite require explicit evidence artifacts from those flows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _truthy_artifact(path: Path | None, keys: tuple[str, ...] = ("ready", "verified")) -> dict[str, Any]:
    if path is None:
        return {"path": None, "verified": False, "payload": None}
    payload = _read_json(path)
    verified = any(payload.get(key) is True for key in keys)
    return {"path": str(path), "verified": verified, "payload": payload}


def _official_feed_check(artifact_dir: Path) -> dict[str, Any]:
    path = _latest_file(artifact_dir, "phase9_velopack_official_download_verify_*.json")
    if path is None:
        return {"path": None, "verified": False, "reason": "missing official download verification artifact"}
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
        "downloaded": downloaded,
        "expected": expected,
        "reason": "" if verified else "official promote/download artifact is incomplete",
    }


def _installed_hash_check(artifact_dir: Path) -> dict[str, Any]:
    path = _latest_file(artifact_dir, "phase9_local_fixed_220_installed_hash_vs_nupkg_*.json")
    if path is None:
        return {"path": None, "verified": False, "reason": "missing installed hash vs nupkg artifact"}
    payload = _read_json(path)
    entries = payload.get("nupkg_costflow_exe") or []
    installed_hash = str(payload.get("installed_sha256") or "").upper()
    nupkg_hashes = {str(entry.get("sha256") or "").upper() for entry in entries if entry.get("sha256")}
    verified = bool(installed_hash and installed_hash in nupkg_hashes)

    nupkg_value = str(payload.get("nupkg") or "")
    nupkg_path = Path(nupkg_value) if nupkg_value else None
    nupkg_file_hash = _sha256(nupkg_path) if nupkg_path and nupkg_path.is_file() else ""

    return {
        "path": str(path),
        "verified": verified,
        "installed": payload.get("installed"),
        "installed_sha256": installed_hash,
        "nupkg": str(nupkg_path) if nupkg_path else "",
        "nupkg_sha256": nupkg_file_hash,
        "nupkg_costflow_exe": entries,
        "reason": "" if verified else "installed exe hash does not match nupkg CostFlow.exe hash",
    }


def collect_strategy_evidence(
    artifact_dir: Path,
    *,
    old_version_artifact: Path | None = None,
    same_version_overwrite_artifact: Path | None = None,
) -> dict[str, Any]:
    official = _official_feed_check(artifact_dir)
    installed_hash = _installed_hash_check(artifact_dir)
    old_version = _truthy_artifact(
        old_version_artifact or _latest_file(artifact_dir, "phase9_old_version_upgrade_*.json"),
        keys=("ready", "old_version_upgrade_verified", "verified"),
    )
    same_version = _truthy_artifact(
        same_version_overwrite_artifact
        or _latest_file(artifact_dir, "phase9_same_version_overwrite_*.json"),
        keys=("ready", "same_version_overwrite_verified", "verified"),
    )

    old_version_upgrade_verified = bool(old_version["verified"])
    same_version_overwrite_verified = bool(same_version["verified"])
    fixed_hash_visible_or_diagnostic = bool(installed_hash["verified"])

    blocking_failures: list[str] = []
    if not official["verified"]:
        blocking_failures.append("official Velopack promote/download verification is missing or incomplete")
    if not old_version_upgrade_verified:
        blocking_failures.append("old-version upgrade evidence is missing")
    if not same_version_overwrite_verified:
        blocking_failures.append("same-version 2.2.0 overwrite/full-setup evidence is missing")
    if not fixed_hash_visible_or_diagnostic:
        blocking_failures.append("fixed build hash is not visible through installed-vs-nupkg diagnostics")

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": not blocking_failures,
        "old_version_upgrade_verified": old_version_upgrade_verified,
        "same_version_overwrite_verified": same_version_overwrite_verified,
        "fixed_hash_visible_or_diagnostic": fixed_hash_visible_or_diagnostic,
        "official_feed_package_verified": bool(official["verified"]),
        "checks": {
            "official_feed": official,
            "installed_fixed_hash": installed_hash,
            "old_version_upgrade": old_version,
            "same_version_overwrite": same_version,
        },
        "blocking_failures": blocking_failures,
        "first_principles_standard": (
            "Users must receive the fixed binary, not merely see a same-named "
            "2.2.0 package in the feed."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--timestamp", default=_utc_stamp())
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--old-version-artifact", type=Path)
    parser.add_argument("--same-version-overwrite-artifact", type=Path)
    args = parser.parse_args(argv)

    payload = collect_strategy_evidence(
        args.artifact_dir,
        old_version_artifact=args.old_version_artifact,
        same_version_overwrite_artifact=args.same_version_overwrite_artifact,
    )
    out = args.json_out or args.artifact_dir / f"phase9_same_version_update_strategy_{args.timestamp}.json"
    _write_json(out, payload)
    print(out)
    return 0 if payload["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

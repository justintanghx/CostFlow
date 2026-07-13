#!/usr/bin/env python3
"""Create and execute an immutable release promotion manifest.

The safe default is manifest generation only.  Remote mutation requires both
``promote`` and the explicit acknowledgement flag.  Versioned assets are
uploaded and verified first; ``releases.win.json`` is always the final upload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FEED_NAME = "releases.win.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _require_hex(value: str, length: int, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != length or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError(f"{field} must be {length} hexadecimal characters")
    return clean


def _asset_role(path: Path, *, version: str) -> str:
    name = path.name
    lower = name.lower()
    if name == FEED_NAME:
        return "feed"
    if name == "assets.win.json":
        return "assets_metadata"
    if name == "RELEASES":
        return "legacy_feed"
    if lower.endswith("-full.nupkg") and version in name:
        return "package_full"
    if lower.endswith("-delta.nupkg") and version in name:
        return "package_delta"
    if lower == f"costflow-full-setup-{version}.exe".lower():
        return "full_setup"
    if lower.endswith("-setup.exe"):
        return "setup"
    if lower.endswith("-portable.zip"):
        return "portable"
    return ""


def _metadata_issues(root: Path, *, version: str, asset_names: set[str]) -> list[str]:
    issues: list[str] = []
    referenced: set[str] = set()
    try:
        assets_payload = json.loads((root / "assets.win.json").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        issues.append(f"invalid assets.win.json: {exc}")
    else:
        if not isinstance(assets_payload, list):
            issues.append("invalid assets.win.json: root must be an array")
        else:
            for item in assets_payload:
                if not isinstance(item, dict) or not str(item.get("RelativeFileName") or ""):
                    issues.append("invalid assets.win.json: asset entry missing RelativeFileName")
                    continue
                referenced.add(str(item["RelativeFileName"]))

    try:
        feed_payload = json.loads((root / FEED_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        issues.append(f"invalid {FEED_NAME}: {exc}")
    else:
        feed_assets = feed_payload.get("Assets") if isinstance(feed_payload, dict) else None
        if not isinstance(feed_assets, list) or not feed_assets:
            issues.append(f"invalid {FEED_NAME}: Assets must be a non-empty array")
        else:
            for item in feed_assets:
                if not isinstance(item, dict) or not str(item.get("FileName") or ""):
                    issues.append(f"invalid {FEED_NAME}: asset entry missing FileName")
                    continue
                if str(item.get("Version") or "") != version:
                    issues.append(
                        f"feed asset version mismatch: {item.get('Version')!r} != {version!r}"
                    )
                referenced.add(str(item["FileName"]))

    for name in sorted(referenced - asset_names):
        issues.append(f"metadata references missing release asset: {name}")
    return issues


def build_promotion_manifest(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_sha256: str,
    signer_thumbprint: str,
) -> dict[str, Any]:
    root = release_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"release directory does not exist: {root}")
    clean_version = str(version or "").strip()
    if not clean_version:
        raise ValueError("version is required")
    source = {
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "archive_sha256": _require_hex(source_archive_sha256, 64, field="source_archive_sha256"),
    }
    signer = _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper()

    assets: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    for path in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        role = _asset_role(path, version=clean_version)
        if not role:
            continue
        if role in seen_roles:
            raise ValueError(f"release directory contains duplicate {role} assets")
        seen_roles.add(role)
        assets.append(
            {
                "name": path.name,
                "path": str(path),
                "role": role,
                "size": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )

    required_roles = {
        "assets_metadata",
        "feed",
        "legacy_feed",
        "package_full",
        "portable",
        "setup",
    }
    missing = sorted(required_roles - seen_roles)
    issues = [f"missing release asset role: {role}" for role in missing]
    empty = [item["name"] for item in assets if int(item["size"]) <= 0]
    issues.extend(f"release asset is empty: {name}" for name in empty)
    if not missing:
        issues.extend(
            _metadata_issues(
                root,
                version=clean_version,
                asset_names={str(item["name"]) for item in assets},
            )
        )
    upload_order = [item["name"] for item in assets if item["role"] != "feed"] + (
        [FEED_NAME] if "feed" in seen_roles else []
    )
    ready = not issues and bool(upload_order) and upload_order[-1] == FEED_NAME
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": ready,
        "version": clean_version,
        "release_dir": str(root),
        "source": source,
        "signer_thumbprint": signer,
        "issues": issues,
        "assets": assets,
        "upload_order": upload_order,
        "feed_published_last": ready,
    }


def load_promotion_manifest(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version", 1) != 1:
        raise ValueError("unsupported promotion manifest schema")
    order = payload.get("upload_order")
    if not isinstance(order, list) or not order or order[-1] != FEED_NAME:
        raise ValueError("feed must be the final upload")
    if len(order) != len(set(str(item) for item in order)):
        raise ValueError("promotion upload_order contains duplicates")
    if payload.get("ready") is not True:
        raise ValueError("promotion manifest is not ready")
    by_name = {
        str(item.get("name")): item
        for item in payload.get("assets") or []
        if isinstance(item, dict)
    }
    if set(order) != set(by_name):
        raise ValueError("promotion upload_order does not match manifest assets")
    for name in order:
        item = by_name[name]
        asset_path = Path(str(item.get("path") or ""))
        if not asset_path.is_file():
            raise ValueError(f"promotion asset is missing: {asset_path}")
        if asset_path.stat().st_size != int(item.get("size") or -1):
            raise ValueError(f"promotion asset size changed: {name}")
        if _sha256(asset_path) != str(item.get("sha256") or "").lower():
            raise ValueError(f"promotion asset hash changed: {name}")
    return payload


def promote(
    manifest: dict[str, Any],
    *,
    upload: Callable[[Path, str], None],
    verify: Callable[[str, int, str], None],
    prefix: str,
) -> None:
    order = [str(item) for item in manifest["upload_order"]]
    if order[-1] != FEED_NAME:
        raise ValueError("feed must be the final upload")
    by_name = {str(item["name"]): item for item in manifest["assets"]}
    clean_prefix = str(prefix or "").strip("/")
    for name in order:
        item = by_name[name]
        remote_key = f"{clean_prefix}/{name}" if clean_prefix else name
        upload(Path(str(item["path"])), remote_key)
        verify(remote_key, int(item["size"]), str(item["sha256"]))


def _coscmd_path() -> str:
    found = shutil.which("coscmd")
    if not found:
        raise RuntimeError("coscmd is not installed or not on PATH")
    return found


def _http_verify(base_url: str, key: str, expected_size: int, expected_hash: str) -> None:
    url = f"{base_url.rstrip('/')}/{key.lstrip('/')}"
    digest = hashlib.sha256()
    size = 0
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=60) as response:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    if size != expected_size:
        raise RuntimeError(f"remote size mismatch for {key}: {size} != {expected_size}")
    if digest.hexdigest() != expected_hash:
        raise RuntimeError(f"remote hash mismatch for {key}")


def _write_manifest(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build")
    build.add_argument("--release-dir", type=Path, required=True)
    build.add_argument("--version", required=True)
    build.add_argument("--source-commit", required=True)
    build.add_argument("--source-tree", required=True)
    build.add_argument("--source-archive-sha256", required=True)
    build.add_argument("--signer-thumbprint", required=True)
    build.add_argument("--json-out", type=Path, required=True)

    apply = subparsers.add_parser("promote")
    apply.add_argument("--manifest", type=Path, required=True)
    apply.add_argument("--prefix", required=True)
    apply.add_argument("--base-url", required=True)
    apply.add_argument("--i-understand-feed-promotion", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "build":
        payload = build_promotion_manifest(
            args.release_dir,
            version=args.version,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            source_archive_sha256=args.source_archive_sha256,
            signer_thumbprint=args.signer_thumbprint,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0 if payload["ready"] else 2

    if not args.i_understand_feed_promotion:
        raise SystemExit("promotion requires --i-understand-feed-promotion")
    payload = load_promotion_manifest(args.manifest)
    coscmd = _coscmd_path()

    def upload(path: Path, key: str) -> None:
        completed = subprocess.run([coscmd, "upload", str(path), key], check=False, timeout=600)
        if completed.returncode != 0:
            raise RuntimeError(f"coscmd upload failed for {key}: {completed.returncode}")

    promote(
        payload,
        upload=upload,
        verify=lambda key, size, digest: _http_verify(args.base_url, key, size, digest),
        prefix=args.prefix,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

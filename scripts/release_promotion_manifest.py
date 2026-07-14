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
RELEASE_EVIDENCE_SCHEMA = "costflow.release_evidence.v1"
PREPARED_EVIDENCE_TYPES = (
    "full_gate",
    "staging",
    "signed_gui",
    "deployed_source",
    "production_smoke",
)
POST_PROMOTE_EVIDENCE_TYPE = "post_promote_smoke"
ROOT = Path(__file__).resolve().parents[1]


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


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"evidence is not readable JSON: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"evidence root must be an object: {path}")
    return payload


def _load_bound_evidence(
    path: Path,
    *,
    evidence_type: str,
    source: dict[str, str],
    signer_thumbprint: str = "",
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"{evidence_type} evidence file is missing: {resolved}")
    payload = _load_json_object(resolved)
    if payload.get("schema") != RELEASE_EVIDENCE_SCHEMA:
        raise ValueError(
            f"{evidence_type} evidence schema must equal {RELEASE_EVIDENCE_SCHEMA}"
        )
    if payload.get("evidence_type") != evidence_type:
        raise ValueError(f"{evidence_type} evidence type does not match")
    if payload.get("release_version") != "2.2.2":
        raise ValueError(f"{evidence_type} evidence release_version must equal 2.2.2")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        raise ValueError(f"{evidence_type} evidence is not terminal passed")
    binding = payload.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    source_fields = {
        "commit": "commit",
        "tree": "tree",
        "source_archive_sha256": "archive_sha256",
    }
    for field, source_field in source_fields.items():
        actual = str(binding.get(field) or "").strip().lower()
        if actual != source[source_field]:
            raise ValueError(f"{evidence_type} evidence {field} does not match source")
    if signer_thumbprint:
        actual_signer = str(payload.get("signer_thumbprint") or "").strip().upper()
        if actual_signer != signer_thumbprint:
            raise ValueError(f"{evidence_type} evidence signer does not match signed build")
    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list) or not raw_artifacts:
        raise ValueError(f"{evidence_type} evidence has no bound artifacts")
    artifacts: list[dict[str, Any]] = []
    for index, raw_artifact in enumerate(raw_artifacts):
        if not isinstance(raw_artifact, dict):
            raise ValueError(f"{evidence_type} artifact[{index}] is not an object")
        label = str(raw_artifact.get("label") or "").strip()
        raw_path = Path(str(raw_artifact.get("path") or ""))
        artifact_path = raw_path if raw_path.is_absolute() else resolved.parent / raw_path
        artifact_path = artifact_path.resolve()
        expected_sha256 = _require_hex(
            raw_artifact.get("sha256"),
            64,
            field=f"{evidence_type}.artifacts[{index}].sha256",
        )
        if not label:
            raise ValueError(f"{evidence_type} artifact[{index}] label is missing")
        if not artifact_path.is_file():
            raise ValueError(
                f"{evidence_type} artifact[{index}] file is missing: {artifact_path}"
            )
        actual_sha256 = _sha256(artifact_path)
        if actual_sha256 != expected_sha256:
            raise ValueError(f"{evidence_type} artifact[{index}] SHA-256 mismatch")
        artifacts.append(
            {
                "label": label,
                "path": str(artifact_path),
                "size": artifact_path.stat().st_size,
                "sha256": actual_sha256,
            }
        )
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": evidence_type,
        "terminal_status": "passed",
        "source": dict(source),
        "artifacts": artifacts,
        **({"signer_thumbprint": signer_thumbprint} if signer_thumbprint else {}),
    }


def build_promotion_manifest(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_sha256: str,
    signer_thumbprint: str,
    evidence_paths: dict[str, Path],
) -> dict[str, Any]:
    root = release_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"release directory does not exist: {root}")
    clean_version = str(version or "").strip()
    if clean_version != "2.2.2":
        raise ValueError("prepared promotion version must equal 2.2.2")
    source = {
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "archive_sha256": _require_hex(source_archive_sha256, 64, field="source_archive_sha256"),
    }
    signer = _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper()
    if set(evidence_paths) != set(PREPARED_EVIDENCE_TYPES):
        missing_evidence = sorted(set(PREPARED_EVIDENCE_TYPES) - set(evidence_paths))
        extra_evidence = sorted(set(evidence_paths) - set(PREPARED_EVIDENCE_TYPES))
        raise ValueError(
            "prepared evidence matrix mismatch: "
            f"missing={missing_evidence}, extra={extra_evidence}"
        )
    evidence = {
        evidence_type: _load_bound_evidence(
            evidence_paths[evidence_type],
            evidence_type=evidence_type,
            source=source,
            signer_thumbprint=signer if evidence_type == "signed_gui" else "",
        )
        for evidence_type in PREPARED_EVIDENCE_TYPES
    }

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
        "schema_version": 2,
        "manifest_type": "prepared",
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": ready,
        "version": clean_version,
        "release_dir": str(root),
        "source": source,
        "signer_thumbprint": signer,
        "evidence": evidence,
        "issues": issues,
        "assets": assets,
        "upload_order": upload_order,
        "feed_upload_planned_last": ready,
    }


def load_promotion_manifest(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 2
        or payload.get("manifest_type") != "prepared"
    ):
        raise ValueError("unsupported promotion manifest schema")
    order = payload.get("upload_order")
    if not isinstance(order, list) or not order or order[-1] != FEED_NAME:
        raise ValueError("feed must be the final upload")
    if len(order) != len(set(str(item) for item in order)):
        raise ValueError("promotion upload_order contains duplicates")
    if payload.get("ready") is not True:
        raise ValueError("promotion manifest is not ready")
    if payload.get("version") != "2.2.2":
        raise ValueError("prepared promotion version must equal 2.2.2")
    if payload.get("feed_upload_planned_last") is not True:
        raise ValueError("prepared manifest does not bind a feed-last upload plan")
    source_raw = payload.get("source")
    source_raw = source_raw if isinstance(source_raw, dict) else {}
    source = {
        "commit": _require_hex(source_raw.get("commit"), 40, field="source.commit"),
        "tree": _require_hex(source_raw.get("tree"), 40, field="source.tree"),
        "archive_sha256": _require_hex(
            source_raw.get("archive_sha256"), 64, field="source.archive_sha256"
        ),
    }
    evidence_raw = payload.get("evidence")
    evidence_raw = evidence_raw if isinstance(evidence_raw, dict) else {}
    if set(evidence_raw) != set(PREPARED_EVIDENCE_TYPES):
        raise ValueError("prepared evidence matrix is incomplete")
    signer = _require_hex(
        payload.get("signer_thumbprint"), 40, field="signer_thumbprint"
    ).upper()
    for evidence_type in PREPARED_EVIDENCE_TYPES:
        declared = evidence_raw.get(evidence_type)
        if not isinstance(declared, dict):
            raise ValueError(f"{evidence_type} evidence descriptor is missing")
        actual = _load_bound_evidence(
            Path(str(declared.get("path") or "")),
            evidence_type=evidence_type,
            source=source,
            signer_thumbprint=signer if evidence_type == "signed_gui" else "",
        )
        if actual != declared:
            raise ValueError(f"{evidence_type} evidence changed after manifest creation")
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


def _git_output(args: list[str]) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed with rc={completed.returncode}")
    return completed.stdout.strip()


def build_terminal_manifest(
    prepared_manifest_path: Path,
    *,
    post_promote_evidence_path: Path,
    tag: str = "v2.2.2",
    main_ref: str = "main",
    git_run: Callable[[list[str]], str] = _git_output,
) -> dict[str, Any]:
    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = load_promotion_manifest(prepared_path)
    source = dict(prepared["source"])
    post_promote = _load_bound_evidence(
        post_promote_evidence_path,
        evidence_type=POST_PROMOTE_EVIDENCE_TYPE,
        source=source,
    )
    tag_name = str(tag or "").strip()
    if tag_name != f"v{prepared['version']}":
        raise ValueError("terminal tag must exactly match the prepared version")
    tag_ref = f"refs/tags/{tag_name}"
    if git_run(["cat-file", "-t", tag_ref]).strip() != "tag":
        raise ValueError(f"{tag_name} must be an annotated tag")
    tag_target = git_run(["rev-list", "-n", "1", tag_name]).strip().lower()
    if tag_target != source["commit"]:
        raise ValueError("annotated tag target does not match prepared source commit")
    main_target = git_run(["rev-parse", main_ref]).strip().lower()
    if main_target != source["commit"]:
        raise ValueError("main ref does not match prepared source commit")
    tag_message = git_run(
        ["for-each-ref", "--format=%(contents)", tag_ref]
    )
    prepared_sha256 = _sha256(prepared_path)
    required_tag_bindings = {
        source["commit"],
        source["tree"],
        source["archive_sha256"],
        prepared_sha256,
        post_promote["sha256"],
        *(str(item["sha256"]) for item in prepared["assets"]),
        *(str(item["sha256"]) for item in prepared["evidence"].values()),
        *(
            str(artifact["sha256"])
            for item in prepared["evidence"].values()
            for artifact in item["artifacts"]
        ),
        *(str(artifact["sha256"]) for artifact in post_promote["artifacts"]),
    }
    message_lower = tag_message.lower()
    missing_bindings = sorted(
        binding for binding in required_tag_bindings if binding.lower() not in message_lower
    )
    if missing_bindings:
        raise ValueError(
            "tag message does not bind every terminal identity hash: "
            f"{missing_bindings}"
        )
    return {
        "schema_version": 2,
        "manifest_type": "terminal",
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": True,
        "version": prepared["version"],
        "source": source,
        "signer_thumbprint": prepared["signer_thumbprint"],
        "prepared_manifest": {
            "path": str(prepared_path),
            "size": prepared_path.stat().st_size,
            "sha256": prepared_sha256,
        },
        "prepared_evidence": prepared["evidence"],
        "promoted_assets": prepared["assets"],
        "upload_order": prepared["upload_order"],
        "feed_published_last": prepared["upload_order"][-1] == FEED_NAME,
        "post_promote_evidence": post_promote,
        "main_ref": {"name": main_ref, "commit": main_target},
        "annotated_tag": {
            "name": tag_name,
            "target_commit": tag_target,
            "object_type": "tag",
            "message_sha256": hashlib.sha256(tag_message.encode("utf-8")).hexdigest(),
        },
    }


def promote(
    manifest: dict[str, Any],
    *,
    upload: Callable[[Path, str], None],
    verify: Callable[[str, int, str], None],
    prefix: str,
) -> None:
    if (
        manifest.get("schema_version") != 2
        or manifest.get("manifest_type") != "prepared"
        or manifest.get("ready") is not True
        or manifest.get("feed_upload_planned_last") is not True
    ):
        raise ValueError("only a ready prepared manifest may be promoted")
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
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("prepared", aliases=["build"])
    build.add_argument("--release-dir", type=Path, required=True)
    build.add_argument("--version", required=True)
    build.add_argument("--source-commit", required=True)
    build.add_argument("--source-tree", required=True)
    build.add_argument("--source-archive-sha256", required=True)
    build.add_argument("--signer-thumbprint", required=True)
    for evidence_type in PREPARED_EVIDENCE_TYPES:
        build.add_argument(
            f"--{evidence_type.replace('_', '-')}-evidence",
            type=Path,
            required=True,
        )
    build.add_argument("--json-out", type=Path, required=True)

    apply = subparsers.add_parser("promote")
    apply.add_argument("--manifest", type=Path, required=True)
    apply.add_argument("--prefix", required=True)
    apply.add_argument("--base-url", required=True)
    apply.add_argument("--i-understand-feed-promotion", action="store_true")

    terminal = subparsers.add_parser("terminal")
    terminal.add_argument("--prepared-manifest", type=Path, required=True)
    terminal.add_argument("--post-promote-evidence", type=Path, required=True)
    terminal.add_argument("--tag", default="v2.2.2")
    terminal.add_argument("--main-ref", default="main")
    terminal.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command in {"prepared", "build"}:
        payload = build_promotion_manifest(
            args.release_dir,
            version=args.version,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            source_archive_sha256=args.source_archive_sha256,
            signer_thumbprint=args.signer_thumbprint,
            evidence_paths={
                evidence_type: getattr(args, f"{evidence_type}_evidence")
                for evidence_type in PREPARED_EVIDENCE_TYPES
            },
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0 if payload["ready"] else 2

    if args.command == "terminal":
        payload = build_terminal_manifest(
            args.prepared_manifest,
            post_promote_evidence_path=args.post_promote_evidence,
            tag=args.tag,
            main_ref=args.main_ref,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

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

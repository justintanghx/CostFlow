#!/usr/bin/env python3
"""Build the independent Phase 7S product (P) and tooling (T) identities."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

PRODUCT_ROOT_FILES = (
    "CostFlow.iss",
    "CostFlow.py",
    "CostFlow.spec",
    "requirements.txt",
    "velopack_poc/InstallCert.ps1",
)
PRODUCT_PREFIXES = (
    "admin_service/",
    "ai_gateway/",
    "business_api/",
    "config/",
    "costflow/",
    "installer/",
    "runtime_hooks/",
)
PRODUCT_EXCLUSIONS = (
    "business_api/authority_mutation_scenarios.py",
    "business_api/full_cloud_cutover_policy_v1.json",
    "business_api/performance_evidence_binding.py",
    "business_api/runtime_security.py",
    "business_api/semantic_parity.py",
    "business_api/semantic_parity_matrix_v1.json",
    "business_api/semantic_parity_producers.py",
    "business_api/semantic_view_surface.py",
)
IDENTITY_POLICY = {
    "version": "costflow.phase7s.pt.v3",
    "product_root_files": list(PRODUCT_ROOT_FILES),
    "product_prefixes": list(PRODUCT_PREFIXES),
    "product_exclusions": list(PRODUCT_EXCLUSIONS),
    "tooling_explicit_files": list(PRODUCT_EXCLUSIONS),
    "classification": (
        "P when path equals a product_root_file or starts with a product_prefix, "
        "except product_exclusions; T contains every tracked non-P path plus every "
        "tooling_explicit_file"
    ),
}


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_descriptor(path: Path) -> dict[str, object]:
    resolved = path.resolve()
    data = resolved.read_bytes()
    return {
        "path": str(resolved),
        "bytes": len(data),
        "sha256": sha256_bytes(data),
    }


def canonical_text_descriptor(path: Path) -> dict[str, object]:
    resolved = path.resolve()
    raw = resolved.read_bytes()
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    logical = text.encode("utf-8")
    return {
        "path": str(resolved),
        "raw_bytes": len(raw),
        "raw_sha256": sha256_bytes(raw),
        "logical_bytes": len(logical),
        "canonical_sha256": sha256_bytes(logical),
    }


def _normalize_path(path: str) -> str:
    return str(path).replace("\\", "/").strip("/")


def is_product_path(path: str) -> bool:
    normalized = _normalize_path(path)
    if normalized in PRODUCT_EXCLUSIONS:
        return False
    return normalized in PRODUCT_ROOT_FILES or normalized.startswith(PRODUCT_PREFIXES)


def classify_tracked_paths(paths: Iterable[str]) -> tuple[list[str], list[str]]:
    tracked = sorted({_normalize_path(path) for path in paths if str(path).strip()})
    product = [path for path in tracked if is_product_path(path)]
    tooling = [path for path in tracked if not is_product_path(path)]
    if set(product) & set(tooling) or sorted(product + tooling) != tracked:
        raise RuntimeError("P/T classification is neither complete nor disjoint")
    return product, tooling


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True, encoding="utf-8").strip()


def _tracked_paths(repo: Path) -> list[str]:
    output = subprocess.check_output(["git", "ls-files", "-z"], cwd=repo)
    return [_normalize_path(path.decode("utf-8")) for path in output.split(b"\0") if path]


def _file_entry(repo: Path, path: str) -> dict[str, object]:
    data = (repo / path).read_bytes()
    return {"path": path, "bytes": len(data), "sha256": sha256_bytes(data)}


def _manifest(
    repo: Path,
    *,
    kind: str,
    paths: list[str],
    head: str,
    tree: str,
    dirty_count: int,
) -> dict[str, Any]:
    payload = {
        "schema": "costflow.release.phase7s.identity_payload.v1",
        "identity_kind": kind,
        "policy": IDENTITY_POLICY,
        "files": [_file_entry(repo, path) for path in paths],
    }
    return {
        "schema": "costflow.release.phase7s.identity_manifest.v1",
        "identity_kind": kind,
        "identity_sha256": sha256_bytes(canonical_json_bytes(payload)),
        "policy_sha256": sha256_bytes(canonical_json_bytes(IDENTITY_POLICY)),
        "head": head,
        "tree": tree,
        "tracked_dirty_count": dirty_count,
        "payload": payload,
    }


def _write_json(path: Path, payload: Any) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def write_identity_manifests(repo: Path, output_dir: Path) -> dict[str, dict[str, Any]]:
    repo = repo.resolve()
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    tracked = _tracked_paths(repo)
    missing = [path for path in tracked if not (repo / path).is_file()]
    if missing:
        raise RuntimeError(f"tracked files missing from worktree: {missing}")
    product, tooling = classify_tracked_paths(tracked)
    head = _git(repo, "rev-parse", "HEAD").lower()
    tree = _git(repo, "rev-parse", "HEAD^{tree}").lower()
    status = _git(repo, "status", "--short", "--untracked-files=no").splitlines()
    result: dict[str, dict[str, Any]] = {}
    for kind, paths in (("P", product), ("T", tooling)):
        path = output_dir / f"{kind}.json"
        manifest = _manifest(
            repo,
            kind=kind,
            paths=paths,
            head=head,
            tree=tree,
            dirty_count=len(status),
        )
        _write_json(path, manifest)
        result[kind] = {
            "identity_sha256": manifest["identity_sha256"],
            "manifest": file_descriptor(path),
        }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    identities = write_identity_manifests(args.repo, args.output_dir)
    print(json.dumps(identities, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

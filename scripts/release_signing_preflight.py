"""Read-only signing-input/readback preparation; never signs or authorizes a run.

This checks owner-selected manifest hashes and bytes, not receipt authenticity.
No environment/credential access, artifact execution, network, or file writes.
Existing Windows verification and release controllers remain authoritative.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
from datetime import datetime
from pathlib import Path, PurePosixPath

REPOSITORY = "justintanghx/CostFlow"
SIGNER = {
    "subject": "CN=CostFlow Code Signing",
    "issuer": "CN=CostFlow Internal CA",
    "thumbprint": "91BBE2E6D18AB05DBF80BC02DDE18C358D58E896",
    "certificate_sha256": "7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e",
    "root_sha256": "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9",
}
MAX_JSON = 4 * 1024 * 1024
MAX_FILES = 10000
MAX_BYTES = 4 * 1024 * 1024 * 1024
PRIVATE_SUFFIXES = {".pfx", ".p12", ".key", ".pem"}


class PreparationError(ValueError):
    """Fixed messages only; input paths and payloads never enter diagnostics."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PreparationError(message)


def _hex(value: object, size: int = 64) -> bool:
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{size}}}", value) is not None


def _sha256(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            result.update(chunk)
    return result.hexdigest()


def _ordinary(path: Path) -> None:
    _require(not any(item.is_symlink() or item.is_junction() for item in (path, *path.parents)),
             "Link input refused")
    _require(stat.S_ISREG(path.stat().st_mode) and path.stat().st_nlink == 1,
             "Ordinary input file required")
    _require(path.suffix.lower() not in PRIVATE_SUFFIXES, "Private material input refused")


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate manifest field")
        result[key] = value
    return result


def _same(actual: object, expected: object) -> bool:
    # JSON equality keeps booleans distinct from integers (False != 0).
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _json(path: Path, expected_sha256: str) -> dict:
    _require(_hex(expected_sha256), "Full owner-selected manifest SHA-256 required")
    _ordinary(path)
    _require(0 < path.stat().st_size <= MAX_JSON, "Manifest size limit exceeded")
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == expected_sha256, "Manifest SHA-256 mismatch")
    value = json.loads(raw, object_pairs_hook=_unique_object)
    _require(isinstance(value, dict), "Manifest object required")
    return value


def check_policy(policy: dict) -> None:
    _require(set(policy) == {"schema", "enabled", "repository", "source", "recipe_sha256",
                            "signer", "timestamp", "execution", "promotion"},
             "Policy field set differs")
    _require(policy["schema"] == "costflow.cloud_signing_policy.v1"
             and policy["enabled"] is False and policy["repository"] == REPOSITORY,
             "Only disabled CostFlow preparation is supported")
    source = policy["source"]
    _require(isinstance(source, dict) and set(source) == {
        "commit", "tree", "release_version", "python", "lock_manifest_sha256"},
        "Source field set differs")
    _require(_hex(source["commit"], 40) and _hex(source["tree"], 40)
             and _hex(source["lock_manifest_sha256"]) and source["python"] == "3.13.7"
             and isinstance(source["release_version"], str)
             and re.fullmatch(r"\d+\.\d+\.\d+", source["release_version"]) is not None,
             "Immutable source/version/Python/lock pins required")
    recipes = policy["recipe_sha256"]
    _require(isinstance(recipes, dict) and set(recipes) == {"CostFlow.spec", "scripts/cloud_dev.py"}
             and all(_hex(value) for value in recipes.values()), "Unsigned recipe pins required")
    _require(policy["signer"] == SIGNER, "Existing leaf/root identity required")
    _require(_same(policy["timestamp"], {
        "required": True, "protocol": "RFC3161", "digest": "sha256",
        "servers": ["http://timestamp.digicert.com", "http://timestamp.sectigo.com",
                    "http://time.certum.pl"], "max_attempts": 3}), "Timestamp policy differs")
    execution = policy["execution"]
    _require(isinstance(execution, dict) and _same(execution, {
        "max_incremental_usd": 0, "existing_resources_only": True, "workflow_enabled": False,
        "key_handoff_approved": False, "persistent_secrets_approved": False,
        "unsigned_build_separate": True, "trusted_event": "workflow_dispatch",
        "owner": "justintanghx", "permissions": {"contents": "read", "actions": "read"},
        "environment_reviewers_assumed": False}), "Disabled zero-spend execution policy required")
    _require(type(execution["max_incremental_usd"]) is int,
             "Integer zero-spend limit required")
    _require(_same(policy["promotion"], {
        "enabled": False, "historical_version": "2.4.6", "target_version": "",
        "rollback_manifest_sha256": "", "approval_sha256": ""}), "Promotion must remain disabled")


def _declared_inventory(rows: object) -> dict[str, dict]:
    _require(isinstance(rows, list) and 0 < len(rows) <= MAX_FILES, "Bounded inventory required")
    declared = {}
    folded = set()
    total = 0
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {"path", "bytes", "sha256"},
                 "Inventory descriptor differs")
        name = row["path"]
        _require(isinstance(name, str) and len(name) <= 240
                 and re.fullmatch(r"[A-Za-z0-9_./ -]+", name) is not None
                 and all(part not in {"", ".", ".."} for part in name.split("/"))
                 and not PurePosixPath(name).is_absolute()
                 and all(not part.endswith((".", " ")) for part in name.split("/")),
                 "Unsafe inventory path")
        _require(name.casefold() not in folded, "Case-insensitive inventory overlap")
        folded.add(name.casefold())
        _require(type(row["bytes"]) is int and row["bytes"] > 0 and _hex(row["sha256"]),
                 "Inventory size/hash invalid")
        total += row["bytes"]
        _require(total <= MAX_BYTES, "Artifact byte limit exceeded")
        declared[name] = row
    return declared


def _inventory(rows: object, root: Path) -> dict[str, dict]:
    declared = _declared_inventory(rows)
    _require(not any(item.is_symlink() or item.is_junction() for item in (root, *root.parents))
             and root.is_dir(), "Ordinary artifact directory required")
    actual = set()
    # rglob does not follow directory symlinks; each encountered link is refused.
    for path in root.rglob("*"):
        _require(not path.is_symlink() and not path.is_junction(), "Link artifact refused")
        if path.is_dir():
            continue
        _ordinary(path)
        name = path.relative_to(root).as_posix()
        _require(name in declared, "Unapproved artifact present")
        row = declared[name]
        _require(path.stat().st_size == row["bytes"] and _sha256(path) == row["sha256"],
                 "Artifact bytes differ from approved inventory")
        actual.add(name)
        _require(len(actual) <= MAX_FILES, "Artifact file limit exceeded")
    _require(actual == set(declared), "Approved artifact missing")
    return declared


def _input_contract(policy: dict, manifest: dict) -> dict[str, dict]:
    check_policy(policy)
    _require(set(manifest) == {"schema", "source", "recipe_sha256", "build", "source_archive",
                              "files", "sign_targets"}
             and manifest["schema"] == "costflow.cloud_signing_input.v1", "Signing input schema differs")
    _require(manifest["source"] == policy["source"]
             and manifest["recipe_sha256"] == policy["recipe_sha256"], "Source/recipe binding differs")
    build = manifest["build"]
    _require(isinstance(build, dict) and set(build) == {
        "repository", "event", "actor", "workflow_commit", "run_id", "run_attempt", "platform",
        "tools"} and build["repository"] == REPOSITORY and build["event"] == "workflow_dispatch"
        and build["actor"] == "justintanghx" and build["platform"] == "win32"
        and _hex(build["workflow_commit"], 40) and isinstance(build["run_id"], str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", build["run_id"]) is not None
        and type(build["run_attempt"]) is int and build["run_attempt"] == 1,
        "Owner-selected Windows build identity required")
    tools = build["tools"]
    _require(isinstance(tools, dict) and set(tools) == {"python", "pyinstaller", "vpk", "inno_setup"}
             and tools["python"] == "3.13.7" and all(
                 isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", value)
                 for value in tools.values()), "Pinned tool versions required")
    descriptor = manifest["source_archive"]
    _require(isinstance(descriptor, dict) and set(descriptor) == {"bytes", "sha256"}
             and type(descriptor["bytes"]) is int and 0 < descriptor["bytes"] <= MAX_BYTES
             and _hex(descriptor["sha256"]), "Frozen source archive descriptor required")
    files = _declared_inventory(manifest["files"])
    targets = manifest["sign_targets"]
    _require(isinstance(targets, list) and targets and "CostFlow.exe" in targets
             and all(isinstance(name, str) and name in files
                     and PurePosixPath(name).suffix.lower() in {".exe", ".dll"} for name in targets)
             and len(set(targets)) == len(targets), "Exact PE signing target allowlist required")
    return files


def verify_input(policy: dict, manifest: dict, root: Path, archive: Path) -> dict:
    _input_contract(policy, manifest)
    descriptor = manifest["source_archive"]
    _ordinary(archive)
    _require(archive.stat().st_size == descriptor["bytes"]
             and _sha256(archive) == descriptor["sha256"], "Frozen source archive bytes differ")
    files = _inventory(manifest["files"], root)
    return {"unsigned_bytes_match": True, "file_count": len(files),
            "sign_target_count": len(manifest["sign_targets"]),
            "build_provenance_authenticated": False, **_disabled()}


def _disabled() -> dict:
    return {"execution_enabled": False, "signing_allowed": False, "promotion_allowed": False,
            "release_qualified": False, "native_verification_performed": False}


def verify_readback(policy: dict, receipt: dict, root: Path, unsigned_manifest: dict,
                    unsigned_sha256: str) -> dict:
    unsigned_files = _input_contract(policy, unsigned_manifest)
    targets = set(unsigned_manifest["sign_targets"])
    _require(_hex(unsigned_sha256), "Approved unsigned manifest hash required")
    _require(set(receipt) == {"schema", "source", "unsigned_manifest_sha256", "files", "signatures"}
             and receipt["schema"] == "costflow.cloud_signing_readback.v1"
             and receipt["source"] == policy["source"]
             and receipt["unsigned_manifest_sha256"] == unsigned_sha256,
             "Signed readback binding differs")
    files = _inventory(receipt["files"], root)
    _require(set(files) == set(unsigned_files), "Signed tree path coverage differs")
    _require(all(files[name] == unsigned_files[name] for name in files if name not in targets),
             "Non-target artifact changed during signing")
    signatures = receipt["signatures"]
    _require(isinstance(signatures, list) and signatures, "Native signature readback required")
    seen = set()
    for record in signatures:
        _require(isinstance(record, dict) and set(record) == {
            "path", "sha256", "signer", "code_signing_eku", "authenticode", "native_trust",
            "signtool_exit_code", "timestamp"}, "Native signature record differs")
        name = record["path"]
        _require(isinstance(name, str) and name in files and name not in seen
                 and PurePosixPath(name).suffix.lower() in {".exe", ".dll"}
                 and record["sha256"] == files[name]["sha256"], "Signature bytes not bound")
        seen.add(name)
        _require(record["signer"] == SIGNER and record["code_signing_eku"] is True
                 and record["authenticode"] == "Valid" and record["native_trust"] is True
                 and type(record["signtool_exit_code"]) is int
                 and record["signtool_exit_code"] == 0, "Signer/native trust verification failed")
        timestamp = record["timestamp"]
        _require(isinstance(timestamp, dict) and set(timestamp) == {
            "protocol", "digest", "verified", "authority_certificate_sha256", "utc"}
            and timestamp["protocol"] == "RFC3161" and timestamp["digest"] == "sha256"
            and timestamp["verified"] is True and _hex(timestamp["authority_certificate_sha256"])
            and isinstance(timestamp["utc"], str) and re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?Z",
                timestamp["utc"]) is not None,
            "Verified RFC3161 SHA-256 timestamp required")
        datetime.fromisoformat(timestamp["utc"].replace("Z", "+00:00"))
    _require(seen == targets, "Approved signing target coverage differs")
    return {"signed_bytes_match": True, "signature_receipt_consistent": True,
            "receipt_authenticated": False, **_disabled()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("input", "readback"))
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--policy-sha256", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--artifact-root", type=Path, required=True)
    parser.add_argument("--source-archive", type=Path)
    parser.add_argument("--unsigned-manifest", type=Path)
    parser.add_argument("--unsigned-manifest-sha256")
    args = parser.parse_args(argv)
    try:
        policy = _json(args.policy, args.policy_sha256)
        manifest = _json(args.manifest, args.manifest_sha256)
        if args.mode == "input":
            _require(args.source_archive is not None, "Explicit frozen source archive required")
            result = verify_input(policy, manifest, args.artifact_root, args.source_archive)
        else:
            _require(args.unsigned_manifest is not None, "Explicit approved unsigned manifest required")
            unsigned = _json(args.unsigned_manifest, args.unsigned_manifest_sha256 or "")
            result = verify_readback(policy, manifest, args.artifact_root, unsigned,
                                     args.unsigned_manifest_sha256 or "")
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        print(json.dumps({"error": "Signing preparation rejected; check policy, binding and bytes",
                          **_disabled()}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

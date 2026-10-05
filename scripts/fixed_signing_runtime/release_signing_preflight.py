"""Read-only signing-input/readback preparation; never signs or authorizes a run.

This checks owner-selected manifest hashes and bytes, not receipt authenticity.
No environment/credential access, artifact execution, network, or file writes.
Existing Windows verification and release controllers remain authoritative.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mmap
import re
import stat
import struct
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

REPOSITORY = "justintanghx/CostFlow"
SIGNING_REPOSITORY = "justintanghx/CostFlow-Signing"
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
    """Fixed messages; inventory errors may attach bounded public relative metadata."""

    def __init__(self, message: str, code: str = "PREPARATION_REJECTED") -> None:
        super().__init__(message)
        self.code = code


def _require(condition: bool, message: str, code: str = "PREPARATION_REJECTED") -> None:
    if not condition:
        raise PreparationError(message, code)


def _hex(value: object, size: int = 64) -> bool:
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{size}}}", value) is not None


def _sha256(path: Path) -> str:
    # Validate before opening even when callers are computing a JSON's local
    # hash. A link must not cause an unintended read before _json rejects it.
    _ordinary(path, public_ca_bundle=path.name == "cacert.pem"
              and path.parent.name == "certifi" and path.parent.parent.name == "_internal")
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            result.update(chunk)
    return result.hexdigest()


def _ordinary(path: Path, *, public_ca_bundle: bool = False) -> None:
    _require(not any(item.is_symlink() or item.is_junction() for item in (path, *path.parents)),
             "Link input refused", "FILE_LINK_REFUSED")
    metadata = path.stat()
    _require(stat.S_ISREG(metadata.st_mode), "Ordinary input file required", "FILE_NOT_REGULAR")
    _require(metadata.st_nlink == 1, "Ordinary input file required", "FILE_HARDLINK_REFUSED")
    if public_ca_bundle:
        import ssl

        _require(path.name == "cacert.pem" and 0 < path.stat().st_size <= MAX_JSON,
                 "Bounded public CA bundle required", "PUBLIC_CA_BYTES_CAP")
        raw = path.read_text(encoding="ascii")
        blocks = re.findall(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----", raw)
        remainder = raw
        for block in blocks:
            remainder = remainder.replace(block, "", 1)
        _require(bool(blocks) and all(not line.strip() or line.startswith("#")
                 for line in remainder.splitlines()), "Only public certificate data allowed", "PUBLIC_CA_CONTENT_REJECTED")
        try:
            # Explicit public data only: new process-local context, no default
            # store loading, OS trust change, network, key or credential access.
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=raw)
        except ssl.SSLError:
            raise PreparationError("Public certificate bundle decode failed", "PUBLIC_CA_DECODE_REJECTED") from None
    else:
        _require(path.suffix.lower() not in PRIVATE_SUFFIXES, "Private material input refused",
                 "PRIVATE_MATERIAL_REFUSED")


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate manifest field", "JSON_DUPLICATE_FIELD")
        result[key] = value
    return result


def _same(actual: object, expected: object) -> bool:
    # JSON equality keeps booleans distinct from integers (False != 0).
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _json(path: Path, expected_sha256: str) -> dict:
    _require(_hex(expected_sha256), "Full owner-selected manifest SHA-256 required", "JSON_HASH_FORMAT")
    _ordinary(path)
    _require(0 < path.stat().st_size <= MAX_JSON, "Manifest size limit exceeded", "JSON_SIZE_LIMIT")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    _require(0 < len(raw) <= MAX_JSON, "Manifest size limit exceeded", "JSON_SIZE_LIMIT")
    _require(hashlib.sha256(raw).hexdigest() == expected_sha256, "Manifest SHA-256 mismatch",
             "JSON_SHA256_MISMATCH")
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_nonfinite_json)
    _require(isinstance(value, dict), "Manifest object required", "JSON_OBJECT_REQUIRED")
    return value


def _nonfinite_json(_: str) -> None:
    raise PreparationError("Non-finite JSON number refused", "JSON_NONFINITE_NUMBER")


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
             and re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.[1-9][0-9]*)?", source["release_version"]) is not None,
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


def _inventory_path_reason(name: object, *, generated: bool = False) -> str | None:
    if not isinstance(name, str) or not name or len(name) > 240:
        return "name_type_or_length"
    if PurePosixPath(name).is_absolute() or ":" in name or "\\" in name:
        return "absolute_drive_stream_or_separator"
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return "empty_or_traversal_component"
    if any(part.endswith((".", " ")) for part in parts):
        return "trailing_dot_or_space"
    # Check Windows legality rather than an ASCII filename whitelist. Qt @2x
    # icons, +Fusion selectors, brackets and Unicode names stay byte-bound.
    if any(char in '<>"|?*' or ord(char) < 32 or ord(char) == 127
           or 0xD800 <= ord(char) <= 0xDFFF for char in name):
        return "windows_reserved_character"
    if any(part.split(".")[0].rstrip(" ").upper() in {
            "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)), "COM¹", "COM²", "COM³",
            "LPT¹", "LPT²", "LPT³"} for part in parts):
        return "windows_device_name"
    return None


def _inventory_path_error(name: object, reason: str) -> PreparationError:
    device = reason == "windows_device_name"
    error = PreparationError("Windows device path refused" if device else "Unsafe inventory path",
                             "INVENTORY_DEVICE_PATH_REJECTED" if device else "INVENTORY_PATH_REJECTED")
    error.public_inventory_diagnostic = _inventory_diagnostic(name, reason)
    return error


def _inventory_diagnostic(name: object, reason: str) -> dict:
    diagnostic = {"reason": reason, "relative_path": None}
    if isinstance(name, str) and len(name) <= 240:
        diagnostic["path_sha256"] = hashlib.sha256(name.encode("utf-8", errors="surrogatepass")).hexdigest()
        # Never print an absolute/drive/traversal/control-bearing input. Actual
        # packer names are relative public application resources, not host paths.
        if (name and name.isascii() and all(32 <= ord(char) <= 126 for char in name)
                and not PurePosixPath(name).is_absolute() and ":" not in name and "\\" not in name
                and all(part not in {"", ".", ".."} for part in name.split("/"))):
            diagnostic["relative_path"] = name
    return diagnostic


def _inventory_size_error(name: str, reason: str, actual_bytes: object) -> PreparationError:
    error = PreparationError("Inventory size/hash invalid", "INVENTORY_SIZE_REJECTED")
    error.public_inventory_diagnostic = _inventory_diagnostic(name, reason)
    error.public_inventory_diagnostic["actual_bytes"] = actual_bytes if type(actual_bytes) is int else None
    return error


def _declared_inventory(rows: object, *, generated: bool = False) -> dict[str, dict]:
    _require(isinstance(rows, list) and 0 < len(rows) <= MAX_FILES, "Bounded inventory required", "INVENTORY_COUNT_REJECTED")
    declared = {}
    folded = set()
    total = 0
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {"path", "bytes", "sha256"},
                 "Inventory descriptor differs", "INVENTORY_DESCRIPTOR_REJECTED")
        name = row["path"]
        reason = _inventory_path_reason(name, generated=generated)
        if reason is not None:
            raise _inventory_path_error(name, reason)
        _require(name.casefold() not in folded, "Case-insensitive inventory overlap", "INVENTORY_PATH_COLLISION")
        folded.add(name.casefold())
        if type(row["bytes"]) is not int or row["bytes"] < 0:
            raise _inventory_size_error(name, "nonnegative_integer_bytes_required", row["bytes"])
        if row["bytes"] == 0 and PurePosixPath(name).suffix.casefold() in {".exe", ".dll", ".pyd", ".sys"}:
            raise _inventory_size_error(name, "empty_native_binary", row["bytes"])
        _require(_hex(row["sha256"]), "Inventory size/hash invalid", "INVENTORY_HASH_REJECTED")
        _require(row["bytes"] != 0 or row["sha256"] == hashlib.sha256(b"").hexdigest(),
                 "Empty resource hash differs", "INVENTORY_HASH_REJECTED")
        total += row["bytes"]
        _require(total <= MAX_BYTES, "Artifact byte limit exceeded", "INVENTORY_BYTES_CAP")
        declared[name] = row
    return declared


def _inventory(rows: object, root: Path) -> dict[str, dict]:
    declared = _declared_inventory(rows)
    _require(not any(item.is_symlink() or item.is_junction() for item in (root, *root.parents))
             and root.is_dir(), "Ordinary artifact directory required", "INVENTORY_ROOT_REJECTED")
    actual = set()
    # rglob does not follow directory symlinks; each encountered link is refused.
    for path in root.rglob("*"):
        _require(not path.is_symlink() and not path.is_junction(), "Link artifact refused", "INVENTORY_LINK_REJECTED")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        _ordinary(path, public_ca_bundle=name == "_internal/certifi/cacert.pem")
        _require(name in declared, "Unapproved artifact present", "INVENTORY_FILE_UNAPPROVED")
        row = declared[name]
        _require(path.stat().st_size == row["bytes"],
                 "Artifact bytes differ from approved inventory", "INVENTORY_FILE_LENGTH_DIFFER")
        _require(_sha256(path) == row["sha256"],
                 "Artifact bytes differ from approved inventory", "INVENTORY_FILE_HASH_DIFFER")
        actual.add(name)
        _require(len(actual) <= MAX_FILES, "Artifact file limit exceeded", "INVENTORY_COUNT_CAP")
    _require(actual == set(declared), "Approved artifact missing", "INVENTORY_FILE_MISSING")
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
    _require(isinstance(tools, dict) and set(tools) in (
        {"python", "pyinstaller"}, {"python", "pyinstaller", "vpk", "inno_setup"})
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
                     and files[name]["bytes"] > 0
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


def verify_source_archive(policy: dict, archive: Path) -> None:
    """Inspect pinned Git source data without extracting or executing it."""
    check_policy(policy)
    _ordinary(archive)
    _require(0 < archive.stat().st_size <= MAX_BYTES, "Frozen archive size limit exceeded")
    # Existing unsigned extension uses git archive, never an arbitrary ZIP or
    # moving-ref download. Inspect selected public source data, never extract/run.
    with zipfile.ZipFile(archive) as source_zip:
        _require(source_zip.comment == policy["source"]["commit"].encode("ascii")
                 and len(source_zip.namelist()) == len(set(source_zip.namelist())),
                 "Frozen Git archive identity differs")
        def source_bytes(name):
            info = source_zip.getinfo(name)
            _require(0 < info.file_size <= MAX_JSON, "Frozen source entry size limit exceeded")
            with source_zip.open(info) as stream:
                return stream.read(MAX_JSON + 1)
        _require(source_bytes(".python-version").decode().strip() == policy["source"]["python"],
                 "Archived Python pin differs")
        version = re.search(r'__version__\s*=\s*"([^"]+)"', source_bytes("costflow/__init__.py").decode())
        _require(version is not None and version[1] == policy["source"]["release_version"],
                 "Archived source version differs")
        for name, expected in {**policy["recipe_sha256"],
                               "requirements/cloud-locks.json": policy["source"]["lock_manifest_sha256"]}.items():
            _require(hashlib.sha256(source_bytes(name)).hexdigest() == expected,
                     "Archived recipe or lock manifest differs")


def prepare_input(policy: dict, build: dict, root: Path, archive: Path,
                  evidence: Path, targets: list[str]) -> dict:
    """Expand the existing cloud_dev unsigned receipt; print only, never build/sign."""
    verify_source_archive(policy, archive)
    for name in ("identity.json", "unsigned-build.json", "self-test.txt"):
        path = evidence / name
        _ordinary(path)
        _require(0 < path.stat().st_size <= MAX_JSON, "Unsigned evidence size limit exceeded")
    identity_path, result_path = evidence / "identity.json", evidence / "unsigned-build.json"
    identity = _json(identity_path, _sha256(identity_path))
    result = _json(result_path, _sha256(result_path))
    self_test = (evidence / "self-test.txt").read_bytes()
    _require(identity["head"] == policy["source"]["commit"]
             and identity["tree"] == policy["source"]["tree"] and identity["dirty"] is False
             and identity["command"] == "build-unsigned" and identity["python"] == "3.13.7"
             and result["schema"] == "costflow.unsigned_build.v1"
             and result["source"] == {"commit": identity["head"], "tree": identity["tree"]}
             and result["release_qualified"] is False
             and result["self_test_sha256"] == hashlib.sha256(self_test).hexdigest()
             and self_test.splitlines() and self_test.splitlines()[-1] == b"SELFTEST_OK"
             and b"SELFTEST_FAILED" not in self_test,
             "Existing unsigned build/self-test receipt differs")
    rows = inventory_rows(root)
    main_rows = [row for row in rows if row["path"] == "CostFlow.exe"]
    _require(len(main_rows) == 1, "Unsigned main executable missing")
    main = main_rows[0]
    _require(result["executable"] == {"name": "CostFlow.exe", "bytes": main["bytes"],
                                      "sha256": main["sha256"]}, "Unsigned executable receipt differs")
    _ordinary(archive)
    manifest = {"schema": "costflow.cloud_signing_input.v1", "source": policy["source"],
                "recipe_sha256": policy["recipe_sha256"], "build": build,
                "source_archive": {"bytes": archive.stat().st_size, "sha256": _sha256(archive)},
                "files": rows, "sign_targets": targets}
    verify_input(policy, manifest, root, archive)
    return manifest


def inventory_rows(root: Path) -> list[dict]:
    rows = []
    for path in sorted(root.rglob("*")):
        _require(not path.is_symlink() and not path.is_junction(), "Link artifact refused", "INVENTORY_LINK_REJECTED")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix()
        _ordinary(path, public_ca_bundle=name == "_internal/certifi/cacert.pem")
        rows.append({"path": name, "bytes": path.stat().st_size,
                     "sha256": _sha256(path)})
        _require(len(rows) <= MAX_FILES, "Artifact file limit exceeded", "INVENTORY_COUNT_CAP")
    _inventory(rows, root)
    return rows


def verify_build_provenance(manifest: dict, build: dict, run: dict, artifact: dict) -> None:
    """Compare independently acquired GitHub metadata; cannot authenticate JSON."""
    _require(set(build) == {"run_id", "artifact_id", "workflow_commit", "workflow_path"}
             and build["run_id"] == manifest["build"]["run_id"]
             and build["workflow_commit"] == manifest["build"]["workflow_commit"]
             and build["workflow_path"] == ".github/workflows/cloud-foundation.yml"
             and isinstance(build["artifact_id"], str)
             and re.fullmatch(r"[1-9][0-9]{0,19}", build["artifact_id"]) is not None,
             "Approved existing unsigned build artifact required")
    _require(type(run["id"]) is int and str(run["id"]) == build["run_id"]
             and type(run["run_attempt"]) is int and run["run_attempt"] == 1
             and run["event"] == "workflow_dispatch" and run["status"] == "completed"
             and run["conclusion"] == "success" and run["head_sha"] == build["workflow_commit"]
             and run["path"] == build["workflow_path"]
             and run["actor"]["login"] == run["triggering_actor"]["login"] == "justintanghx"
             and run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPOSITORY
             and type(artifact["id"]) is int and str(artifact["id"]) == build["artifact_id"]
             and artifact["expired"] is False
             and artifact["name"] == f"costflow-prepared-unsigned-{build['run_id']}-attempt1"
             and type(artifact["workflow_run"]["id"]) is int
             and artifact["workflow_run"]["id"] == run["id"]
             and artifact["workflow_run"]["head_sha"] == run["head_sha"]
             and type(artifact["size_in_bytes"]) is int and 0 < artifact["size_in_bytes"] <= MAX_BYTES,
             "GitHub unsigned run/artifact provenance differs")


def verify_intake(policy: dict, manifest: dict, root: Path, build: dict,
                  run: dict, artifact: dict) -> dict:
    """Accept only the existing builder's exact public transport layout."""
    _require(root.is_dir() and not any(path.is_symlink() or path.is_junction()
             for path in (root, *root.parents)), "Ordinary intake directory required")
    _require({path.name for path in root.iterdir()} == {
        "unsigned.json", "source.zip", "payload", "evidence"}, "Unsigned bundle layout differs")
    input_path = root / "unsigned.json"
    _require(_same(_json(input_path, _sha256(input_path)), manifest), "Intake manifest differs")
    evidence = root / "evidence"
    _require(evidence.is_dir() and not evidence.is_symlink() and not evidence.is_junction()
             and {path.name for path in evidence.iterdir()} == {
                 "BUSINESS.json", "candidate.json", "full_gate.json", "pytest_summary.json",
                 "touched_source_ruff.json"}, "Qualification transport layout differs")
    for path in evidence.iterdir():
        _ordinary(path)
        _require(0 < path.stat().st_size <= MAX_JSON, "Qualification transport size differs")
    verify_input(policy, manifest, root / "payload", root / "source.zip")
    verify_source_archive(policy, root / "source.zip")
    verify_build_provenance(manifest, build, run, artifact)
    return {"intake_consistent": True, "build_provenance_authenticated": False, **_disabled()}


def verify_owner_authority(policy: dict, approval: dict, context: dict, *,
                           expected_ref: str = "refs/heads/cloud/signing-owner-activation") -> None:
    """Shared custody/native authority; each caller first checks its own input schema."""
    _require(expected_ref in {"refs/heads/cloud/signing-owner-activation",
                             "refs/heads/cloud/signing-owner-internal-v5",
                             "refs/tags/costflow-signing-fixed-v1",
                             "refs/tags/costflow-signing-fixed-v2",
                             "refs/tags/costflow-signing-fixed-v3",
                             "refs/tags/costflow-signing-fixed-v4",
                             "refs/tags/costflow-signing-fixed-v5"},
             "Explicit signing route required")
    implementation = approval["implementation"]
    _require(set(implementation) == {"commit", "tree"}
             and all(_hex(value, 40) for value in implementation.values())
             and context["implementation"] == implementation, "Immutable implementation differs")
    _require(set(context) == {"repository", "event", "actor", "triggering_actor", "attempt",
                              "workflow_sha", "approved_workflow_sha", "ref", "implementation"}
             and context["repository"] == SIGNING_REPOSITORY and context["event"] == "workflow_dispatch"
             and context["actor"] == context["triggering_actor"] == "justintanghx"
             and type(context["attempt"]) is int and context["attempt"] == 1
             and _hex(context["workflow_sha"], 40)
             and context["workflow_sha"] == context["approved_workflow_sha"]
             and context["ref"] == expected_ref,
             "Owner-only immutable manual signing context required")
    custody = approval["custody"]
    review = custody["access_review"]
    expected_review = {
        "owner_only": True, "codex_app_excluded": True,
        "other_writer_app_token_access_reviewed": True,
        "source_read_token_repository": REPOSITORY,
        "source_read_token_permissions": {"contents": "read", "actions": "read"},
    }
    _require(isinstance(review, dict) and set(review) == set(expected_review) | {"credential_custody"}
             and _same({key: review[key] for key in expected_review}, expected_review),
             "Reviewed repository/client access required", "CUSTODY_ACCESS_REVIEW_REJECTED")
    clients = review["credential_custody"]
    _require(isinstance(clients, dict) and set(clients) == {"mode", "other_writers_absent", "owner_attestation_sha256"}
             and _hex(clients["owner_attestation_sha256"]),
             "Separate owner credential-custody attestation required", "CUSTODY_CLIENT_ATTESTATION_REQUIRED")
    _require((clients["mode"] == "owner-trusted-clients" and clients["other_writers_absent"] is False)
             or (clients["mode"] == "exclusive-owner-credentials" and clients["other_writers_absent"] is True),
             "Reviewed grants do not establish absent writers", "CUSTODY_WRITER_ABSENCE_CONTRADICTED")
    _require(set(custody) == {"approved", "destination", "pfx_sha256", "pfx_bytes", "access_review"}
             and custody["approved"] is True
             and custody["destination"] == f"{SIGNING_REPOSITORY} repository Actions secrets"
             and _hex(custody["pfx_sha256"]) and type(custody["pfx_bytes"]) is int
             and 0 < custody["pfx_bytes"] <= 36864, "Separate bounded custody approval required")
    signing = approval["signing"]
    try:
        from scripts.cloud_signing_trust import check_trust_policy
    except ModuleNotFoundError:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from scripts.cloud_signing_trust import check_trust_policy
    _require(set(signing) == {"approved", "native_rehearsal_sha256", "zero_spend_sha256",
                              "signtool_path", "signtool_sha256", "trust"}
             and signing["approved"] is True and all(_hex(signing[key]) for key in (
                 "native_rehearsal_sha256", "zero_spend_sha256", "signtool_sha256"))
             and signing["signtool_path"] == (
                 "C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe"),
             "Native rehearsal, tool, trust and zero-spend approval required")
    check_trust_policy(signing["trust"])
    if "confirmation" in approval:
        _require(isinstance(approval["confirmation"], dict), "Typed public Root confirmation required")
        confirmation_enabled = approval["confirmation"].get("approved") is True
        _require((not confirmation_enabled or (isinstance(signing["trust"], dict)
                 and signing["trust"]["mode"] == "disposable-current-user-root-internal-test-v1"))
                 and _same(approval["confirmation"], {
                     "mode": "single-targeted-public-ca-yes-v1", "approved": confirmation_enabled,
                     "root_sha256": SIGNER["root_sha256"],
                     "root_sha1": "87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4",
                     "max_add_attempts": 1, "max_owned_delete_attempts": 1,
                     "unknown_dialogs_stop": True, "preserve_windows_protection": True}),
                 "Exact once-per-operation public Root confirmation scope required")


def verify_approval(policy: dict, manifest: dict, approval: dict, root: Path,
                    context: dict, run: dict, artifact: dict) -> dict:
    """Owner hash-selected approval plus GitHub API readbacks; no implied gate pass."""
    _input_contract(policy, manifest)
    fields = {"schema", "enabled", "repository", "implementation", "source",
              "policy_sha256", "unsigned_manifest_sha256", "build", "custody",
              "signing", "qualification", "promotion_allowed"}
    _require(set(approval) in (fields, fields | {"confirmation"})
             and approval["schema"] == "costflow.prepared_signing_approval.v3"
             and approval["enabled"] is True and approval["repository"] == SIGNING_REPOSITORY
             and approval["source"] == policy["source"] and approval["promotion_allowed"] is False,
             "Exact enabled owner execution approval required")
    verify_owner_authority(policy, approval, context)
    build = approval["build"]
    verify_build_provenance(manifest, build, run, artifact)
    qualification = approval["qualification"]
    _require(set(qualification) == {"candidate_kind", "source", "evidence", "post_sign_gates"}
             and qualification["candidate_kind"] == "current_source"
             and qualification["source"] == policy["source"]
             and qualification["post_sign_gates"] == ["BUSINESS", "signed-GUI", "installation",
                                                       "upgrade", "rollback", "release-tail"],
             "Current-candidate and later qualification gates must remain explicit")
    _require(set(qualification["evidence"]) == {"BUSINESS.json", "candidate.json", "full_gate.json",
                                               "pytest_summary.json", "touched_source_ruff.json"},
             "Owner-reviewed current-source evidence required")
    for name, descriptor in qualification["evidence"].items():
        _require(set(descriptor) == {"bytes", "sha256"} and type(descriptor["bytes"]) is int
                 and 0 < descriptor["bytes"] <= MAX_JSON and _hex(descriptor["sha256"]),
                 "Qualification evidence descriptor differs")
        path = root / "evidence" / name
        _ordinary(path)
        _require(path.stat().st_size == descriptor["bytes"] and _sha256(path) == descriptor["sha256"],
                 "Approved qualification evidence bytes differ")
    # These are retained gate formats, never a replacement gate run. The owner
    # selects their exact bytes; release controllers still revalidate originals.
    try:
        from business_api.performance_evidence_binding import _business_gate_is_green
    except ModuleNotFoundError:
        # Direct CLI starts in scripts/; add only the trusted implementation root.
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from business_api.performance_evidence_binding import _business_gate_is_green
    evidence = {name: _json(root / "evidence" / name, descriptor["sha256"])
                for name, descriptor in qualification["evidence"].items()}
    business, candidate, full_gate = [evidence[name] for name in
                                     ("BUSINESS.json", "candidate.json", "full_gate.json")]
    _require(_business_gate_is_green(business), "Retained BUSINESS gate is not GREEN")
    for record, field in ((business, "release_identity"), (candidate, "release_binding")):
        binding = record.get(field, {})
        _require(isinstance(binding, dict) and all(binding.get(key) == policy["source"][key]
                 for key in ("commit", "tree", "release_version"))
                 and binding.get("source_archive_sha256") == manifest["source_archive"]["sha256"]
                 and record.get("execution_performed") is not False
                 and record.get("schema") != "costflow.product_business_evidence_binding.v1"
                 and str(record.get("terminal_status") or "").casefold() != "unverified"
                 and str(record.get("acceptance_status") or "").casefold() != "unverified",
                 "Current-source gate identity/execution differs")
    _require(candidate.get("schema") == "costflow.product_candidate_behavior.report.v1"
             and candidate.get("gate_name") == "PRODUCT_CANDIDATE_BEHAVIOR_GATE"
             and candidate.get("evidence_type") == candidate.get("evidence_phase") == "candidate_behavior"
             and candidate.get("release_version") == policy["source"]["release_version"]
             and candidate.get("status") == "GREEN" and candidate.get("ready") is True
             and candidate.get("candidate_behavior_ready") is True,
             "Retained current-candidate gate is not GREEN")
    sections = [section for section in full_gate.get("sections", []) if section.get("gating") is True]
    _require(full_gate.get("schema") == "costflow.quality_gate.v2"
             and full_gate.get("source_commit") == policy["source"]["commit"]
             and full_gate.get("source_tree") == policy["source"]["tree"]
             and full_gate.get("tracked_worktree_clean") is True
             and full_gate.get("terminal_status") == "passed"
             and type(full_gate.get("aggregate_exit_code")) is int and full_gate["aggregate_exit_code"] == 0
             and full_gate.get("postgres_required") is True
             and full_gate.get("postgres_binding_mode") == "explicit_dsn" and len(sections) >= 5
             and all(section.get("passed") is True for section in sections)
             and all(sum(section.get("name") == name for section in sections) == 1
                     for name in ("postgres_contract", "ruff")),
             "Retained current-source quality gate is not GREEN")
    # Preserve release.ps1's raw lane-C and touched-source Ruff checks. Artifact
    # transport changes the directory, never the original receipt bytes/hash.
    for field, name in (("pytest_summary", "pytest_summary.json"),
                        ("touched_source_ruff", "touched_source_ruff.json")):
        descriptor = full_gate.get(field, {})
        _require(descriptor.get("exists") is True
                 and descriptor.get("sha256") == qualification["evidence"][name]["sha256"],
                 "Full gate raw receipt binding differs")
    summary = evidence["pytest_summary.json"]
    lane_c = [row for row in summary.get("lanes", []) if row.get("lane") == "C"]
    _require(summary.get("postgres_binding_mode") == "explicit_dsn" and len(lane_c) == 1
             and lane_c[0].get("ready") is True and type(lane_c[0].get("exit_code")) is int
             and lane_c[0]["exit_code"] == 0 and type(lane_c[0].get("counts", {}).get("tests")) is int
             and lane_c[0]["counts"]["tests"] > 0 and all(
                 type(lane_c[0]["counts"].get(key)) is int and lane_c[0]["counts"][key] == 0
                 for key in ("failures", "errors", "skipped")),
             "Retained real-PostgreSQL zero-skip lane is not GREEN")
    ruff = evidence["touched_source_ruff.json"]
    _require(ruff.get("schema") == "costflow.touched_ruff.v1" and ruff.get("ready") is True
             and ruff.get("head_commit") == policy["source"]["commit"]
             and type(ruff.get("new_diagnostic_count")) is int and ruff["new_diagnostic_count"] == 0,
             "Retained touched-source Ruff is not GREEN")
    _require(_hex(approval["policy_sha256"]) and _hex(approval["unsigned_manifest_sha256"]),
             "Approval policy/input hashes required")
    return {"approval_consistent": True, "api_readback_consistent": True,
            "qualification_evidence_authenticated": False, "custody_access_authenticated": False,
            **_disabled()}


def _disabled() -> dict:
    return {"execution_enabled": False, "signing_allowed": False, "promotion_allowed": False,
            "release_qualified": False, "native_verification_performed": False}


def verify_readback(policy: dict, receipt: dict, root: Path, unsigned_manifest: dict,
                    unsigned_sha256: str) -> dict:
    unsigned_files = _input_contract(policy, unsigned_manifest)
    return _verify_readback_records(policy, receipt, root, unsigned_manifest, unsigned_sha256, unsigned_files)


def _verify_readback_records(policy: dict, receipt: dict, root: Path, unsigned_manifest: dict,
                             unsigned_sha256: str, unsigned_files: dict, *,
                             internal_schema: str = "costflow.cloud_signing_readback.v2") -> dict:
    """Shared native signature and unchanged-file checks after explicit input validation."""
    _require(internal_schema in {"costflow.cloud_signing_readback.v2",
                                 "costflow.internal_test_signing_readback.v1"},
             "Explicit internal readback schema required")
    targets = set(unsigned_manifest["sign_targets"])
    _require(_hex(unsigned_sha256), "Approved unsigned manifest hash required")
    internal = receipt.get("schema") == internal_schema
    expected_fields = {"schema", "source", "unsigned_manifest_sha256", "files", "signatures"}
    if internal:
        expected_fields.add("verification_policy")
    _require(set(receipt) == expected_fields
             and receipt["schema"] == (internal_schema if internal else "costflow.cloud_signing_readback.v1")
             and (not internal or receipt["verification_policy"] == "internal-disposable-test-v1")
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
        expected_signature = {
            "path", "sha256", "signer", "code_signing_eku", "authenticode", "native_trust",
            "signtool_exit_code", "timestamp"}
        if internal:
            expected_signature.add("internal_verification")
        _require(isinstance(record, dict) and set(record) == expected_signature, "Native signature record differs")
        name = record["path"]
        _require(isinstance(name, str) and name in files and name not in seen
                 and PurePosixPath(name).suffix.lower() in {".exe", ".dll"}
                 and record["sha256"] == files[name]["sha256"], "Signature bytes not bound")
        seen.add(name)
        _require(record["signer"] == SIGNER and record["code_signing_eku"] is True
                 and record["authenticode"] == "Valid" and record["native_trust"] is True
                 and type(record["signtool_exit_code"]) is int
                 and record["signtool_exit_code"] == 0, "Signer/native trust verification failed")
        if internal:
            # One shared contract, imported lazily for the direct CLI too.
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from scripts.cloud_signing_trust import check_internal_verification
            check_internal_verification(record["internal_verification"])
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


def verify_publication(policy: dict, receipt: dict, root: Path, unsigned: dict,
                       unsigned_sha256: str, result: dict, approval_sha256: str,
                       readback_sha256: str) -> dict:
    """Check native-result/cleanup consistency after key removal, before upload."""
    verify_readback(policy, receipt, root, unsigned, unsigned_sha256)
    return _verify_publication_result(policy, unsigned, unsigned_sha256, result, approval_sha256, readback_sha256)


def _verify_publication_result(policy: dict, unsigned: dict, unsigned_sha256: str,
                               result: dict, approval_sha256: str, readback_sha256: str, *,
                               result_schema: str = "costflow.prepared_signing_result.v3") -> dict:
    """Shared exact native cleanup and TSA-attempt checks; never implies a release gate."""
    _require(result_schema in {"costflow.prepared_signing_result.v3",
                               "costflow.internal_test_signing_result.v1"},
             "Explicit native result schema required")
    _require(set(result) == {"schema", "stage", "succeeded", "source", "approval_sha256",
                            "unsigned_manifest_sha256", "readback_sha256", "attempts", "cleanup", "native_codes",
                            "release_qualified", "promotion_allowed"}
             and result["schema"] == result_schema
             and result["stage"] == "complete" and result["succeeded"] is True
             and result["source"] == policy["source"] and _hex(approval_sha256)
             and result["approval_sha256"] == approval_sha256
             and result["unsigned_manifest_sha256"] == unsigned_sha256
             and _hex(readback_sha256) and result["readback_sha256"] == readback_sha256
             and result["release_qualified"] is False and result["promotion_allowed"] is False,
             "Successful hash-bound native result required")
    _require(_same(result["cleanup"], {"certificate_absent": True, "key_container_absent": True,
             "mutation_outcome_known": True, "key_creation_confirmed": True,
             "certificate_creation_confirmed": True, "ownership_identity_verified": True,
             "key_handle_delete_succeeded": True, "certificate_context_delete_succeeded": True,
             "provider_release_succeeded": True, "key_finalized": True,
             "script_private_blob_file_created": False, "buffer_clear_attempted": True,
             "secret_references_released": True, "abrupt_termination_proved": False}),
             "Owned certificate/key cleanup unverified")
    _require(_same(result["native_codes"], {
        "ProviderOpen": "0x00000000", "Create": "0x00000000", "NativeCreate": "0x00000000", "LoadPrivateBlob": "0x00000000",
        "ExportPolicy": "0x00000000", "Finalize": "0x00000000", "KeyDelete": "0x00000000",
        "KeyFree": None, "ProviderFree": "0x00000000", "CertificateAdd": True,
        "CertificateAddError": "0x00000000", "CertificateDelete": True,
        "CertificateDeleteError": "0x00000000", "ExceptionOperations": []}),
        "Exclusive creation/finalization and exact-handle cleanup codes unverified")
    attempts = result["attempts"]
    _require(isinstance(attempts, list) and 0 < len(attempts) <= 3 * len(unsigned["sign_targets"]),
             "Bounded signing attempts required")
    for target in unsigned["sign_targets"]:
        rows = [row for row in attempts if row.get("path") == target]
        _require(1 <= len(rows) <= 3 and all(set(row) == {"path", "endpoint", "exit_code"}
                 and type(row["exit_code"]) is int and row["exit_code"] >= 0
                 and row["endpoint"] == policy["timestamp"]["servers"][index]
                 for index, row in enumerate(rows))
                 and rows[-1]["exit_code"] == 0
                 and all(row["exit_code"] != 0 for row in rows[:-1]),
                 "Timestamped attempt sequence differs")
    _require(all(row["path"] in unsigned["sign_targets"] for row in attempts),
             "Unapproved signing attempt")
    return {"publication_receipt_consistent": True, "receipt_authenticated": False, **_disabled()}


def verify_prepared_handoff(handoff: Path, handoff_sha256: str, root: Path) -> tuple[dict, dict]:
    """Read the shared public handoff after positive native cleanup."""
    context = _json(handoff, handoff_sha256)
    _require(set(context) == {"schema", "policy", "unsigned", "readback", "result",
                             "source_archive", "approval_sha256"}
             and context["schema"] == "costflow.prepared_package_handoff.v1",
             "Prepared packaging handoff differs")
    loaded = {}
    for name in ("policy", "unsigned", "readback", "result", "source_archive"):
        item = context[name]
        _require(isinstance(item, dict) and set(item) == {"path", "sha256"}
                 and isinstance(item["path"], str) and Path(item["path"]).is_absolute(),
                 "Explicit public packaging input required")
        if name != "source_archive":
            loaded[name] = _json(Path(item["path"]), item["sha256"])
    policy, unsigned, readback, result = [loaded[name] for name in
                                         ("policy", "unsigned", "readback", "result")]
    check_policy(policy)
    archive = Path(context["source_archive"]["path"])
    _ordinary(archive)
    _require(0 < archive.stat().st_size <= MAX_BYTES, "Source archive size differs")
    _require(_hex(context["source_archive"]["sha256"])
             and _same(unsigned["source_archive"], {
                 "bytes": archive.stat().st_size,
                 "sha256": context["source_archive"]["sha256"]})
             and _sha256(archive) == context["source_archive"]["sha256"],
             "Prepared packaging source archive differs")
    verify_source_archive(policy, archive)
    verify_publication(policy, readback, root, unsigned,
                       context["unsigned"]["sha256"], result,
                       context["approval_sha256"], context["readback"]["sha256"])
    return context, loaded


def verify_packaged_tree(receipt: dict, package: Path, layout: str,
                         additions: list[dict] | None = None, *, main_exe: str = "CostFlow.exe",
                         diagnostics: dict | None = None) -> dict:
    """Read every packaged byte against the signed tree, never just the EXE.

    Generated package metadata must be separately inventoried. This does not
    verify installer signatures, delta reconstruction, installation or release.
    """
    try:
        from costflow.services.package_content import package_content_digest
    except ModuleNotFoundError:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from costflow.services.package_content import package_content_digest
    _require(layout in {"update", "portable", "velopack_portable", "full_nupkg", "transport"}, "Explicit package layout required", "PACKAGED_LAYOUT_REJECTED")
    _ordinary(package)
    _require(0 < package.stat().st_size <= MAX_BYTES, "Package byte limit exceeded", "PACKAGED_BYTES_CAP")
    before = _sha256(package)
    # Retained shared validation rejects ZIP aliases, links, encryption, Windows
    # device names, collisions and excessive unpacked sizes before member reads.
    content = package_content_digest(package)
    prefix = {"update": "", "portable": "current/", "velopack_portable": "current/",
              "full_nupkg": "lib/app/", "transport": "payload/"}[layout]
    _require(isinstance(receipt, dict) and "files" in receipt,
             "Packaged receipt files required", "PACKAGED_RECEIPT_REJECTED")
    declared = _declared_inventory(receipt["files"])
    expected = {prefix + name: row for name, row in declared.items()}
    if layout == "velopack_portable":
        _require(isinstance(main_exe, str) and re.fullmatch(r"[A-Za-z0-9_-]+\.exe", main_exe) is not None,
                 "Explicit Velopack main executable required", "PACKAGED_MAIN_EXE_REJECTED")
        stub = PurePosixPath(main_exe).stem + "_ExecutionStub.exe"
        _require({main_exe, stub, "Squirrel.exe", "sq.version"} <= set(declared),
                 "Approved Velopack generated payload required", "PACKAGED_GENERATED_PAYLOAD_MISSING")
        expected.pop(prefix + "Squirrel.exe")
        expected.pop(prefix + stub)
        expected["Update.exe"] = declared["Squirrel.exe"]
        expected[main_exe] = declared[stub]
    extra = _declared_inventory(additions, generated=True) if additions else {}
    _require(all(PurePosixPath(name).suffix.lower() not in PRIVATE_SUFFIXES | {".exe", ".dll"}
                 for name in extra), "Private material or executable additions refused", "PACKAGED_ADDITION_PRIVATE_OR_EXECUTABLE")
    _require(not any(name.casefold() in {key.casefold() for key in expected}
             for name in extra), "Generated metadata overlaps the signed payload", "PACKAGED_ADDITION_OVERLAP")
    if layout == "full_nupkg":
        _require(all(not name.casefold().startswith(prefix) and (
            name == "[Content_Types].xml" or name == "_rels/.rels"
            or ("/" not in name and name.endswith(".nuspec"))
            or (name.startswith("package/services/metadata/core-properties/")
                and name.endswith(".psmdcp")))
            for name in extra), "Only separately inventoried NuGet metadata allowed", "PACKAGED_METADATA_PATH_REJECTED")
    expected.update(extra)
    if layout in {"portable", "velopack_portable"}:
        _require(".portable" not in extra, "Portable marker must be empty", "PACKAGED_PORTABLE_MARKER_REJECTED")
        expected[".portable"] = {"bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()}
    with zipfile.ZipFile(package) as archive:
        files = [info for info in archive.infolist() if not info.is_dir()]
        _require({info.filename for info in files} == set(expected), "Packaged tree path coverage differs", "PACKAGED_TREE_PATH_COVERAGE")
        for index, info in enumerate(files):
            row = expected[info.filename]
            if diagnostics is not None:
                diagnostics["member_index"] = index
                diagnostics["member_expected_bytes"] = row["bytes"]
                diagnostics["member_actual_bytes"] = info.file_size
            _require(info.file_size == row["bytes"], "Packaged member length differs", "PACKAGED_MEMBER_LENGTH")
            with archive.open(info) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if diagnostics is not None:
                diagnostics["member_expected_sha256"] = row["sha256"]
                diagnostics["member_actual_sha256"] = digest
            _require(digest == row["sha256"], "Packaged member bytes differ", "PACKAGED_MEMBER_BYTES")
    _require(_sha256(package) == before, "Package changed during readback", "PACKAGE_CHANGED_DURING_READBACK")
    return {"packaged_tree_matches": True, "layout": layout, "sha256": before,
            "content_digest": content, "receipt_authenticated": False, **_disabled()}


VELOPACK_BUNDLE_MARKER = bytes.fromhex(
    "94f0b17b6893e02937eb34ef53aae7d42b54f5707ef5d6f57854983e5e94ed7d")


def verify_velopack_setup_bound(setup: Path, package: Path) -> dict:
    """Read the locked v1.2.0 bundle header and exact embedded nupkg bytes.

    Source: Velopack f2edcbca, Packaging.Windows/SetupBundle.cs and bins/setup.rs.
    No extraction or executable launch; appended Authenticode data is permitted,
    but this neither verifies native trust nor proves installation behavior.
    """
    _ordinary(setup)
    _ordinary(package)
    _require(0 < setup.stat().st_size <= MAX_BYTES and 0 < package.stat().st_size <= MAX_BYTES
             and setup.resolve() != package.resolve(), "Separate bounded Setup/package required", "VELOPACK_SETUP_INPUT_REJECTED")
    setup_sha, package_sha = _sha256(setup), _sha256(package)
    with setup.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
        position = mapped.find(VELOPACK_BUNDLE_MARKER)
        _require(position >= 16 and mapped.find(VELOPACK_BUNDLE_MARKER, position + 1) == -1,
                 "Unique Velopack bundle header required", "VELOPACK_SETUP_HEADER_REJECTED")
        offset, length = struct.unpack_from("<qq", mapped, position - 16)
        _require(mapped[:2] == b"MZ", "Velopack embedded package range differs", "VELOPACK_SETUP_PE_HEADER_REJECTED")
        _require(position + len(VELOPACK_BUNDLE_MARKER) <= offset,
                 "Velopack embedded package range differs", "VELOPACK_SETUP_OFFSET_REJECTED")
        _require(length == package.stat().st_size,
                 "Velopack embedded package range differs", "VELOPACK_SETUP_LENGTH_REJECTED")
        _require(offset + length <= len(mapped),
                 "Velopack embedded package range differs", "VELOPACK_SETUP_BOUNDS_REJECTED")
        digest = hashlib.sha256()
        for start in range(offset, offset + length, 1024 * 1024):
            digest.update(mapped[start:min(start + 1024 * 1024, offset + length)])
        _require(digest.hexdigest() == package_sha, "Velopack embedded nupkg bytes differ", "VELOPACK_SETUP_BYTES_DIFFER")
    _require(_sha256(setup) == setup_sha, "Setup/package changed during readback", "VELOPACK_SETUP_HASH_CHANGED")
    _require(_sha256(package) == package_sha, "Setup/package changed during readback", "VELOPACK_SETUP_PACKAGE_HASH_CHANGED")
    return {"setup_sha256": setup_sha, "package_sha256": package_sha,
            "embedded_offset": offset, "embedded_bytes": length, "embedded_package_matches": True,
            "installer_executed": False, "signature_verified": False, **_disabled()}


def verify_inno_payload_bound(extracted: Path, setup: Path, ca: Path,
                              install_script: Path, full_package: Path) -> dict:
    """Bind all three FullSetup files after independent read-only extraction.

    This checks public bytes only. It grants no CA import or installer execution
    and does not authenticate the extractor's invocation or native signatures.
    """
    for path in (setup, ca, install_script):
        _ordinary(path)
    _require(_sha256(ca) == SIGNER["root_sha256"], "Bundled public root differs", "INNO_PUBLIC_CA_DIFFER")
    expected = [{"path": "tmp/" + name, "bytes": path.stat().st_size, "sha256": _sha256(path)}
                for name, path in (("CostFlow-Setup.exe", setup), ("costflow_ca.cer", ca),
                                   ("InstallCert.ps1", install_script))]
    inputs = [{"path": str(path.absolute()), "bytes": row["bytes"], "sha256": row["sha256"]}
              for path, row in zip((setup, ca, install_script), expected, strict=True)]
    _require(inventory_rows(extracted) == sorted(expected, key=lambda row: row["path"]),
             "FullSetup embedded payload differs", "INNO_EMBEDDED_PAYLOAD_DIFFER")
    bundle = verify_velopack_setup_bound(extracted / "tmp/CostFlow-Setup.exe", full_package)
    for descriptor in inputs:
        _bound_public_file(descriptor)
    _require(inventory_rows(extracted) == sorted(expected, key=lambda row: row["path"]),
             "FullSetup payload changed during readback", "INNO_PAYLOAD_CHANGED")
    return {"embedded_files_match": True, "file_count": 3, "velopack_setup": bundle,
            "extractor_authenticated": False, "installer_executed": False,
            "trust_store_changed": False, **_disabled()}


def _bound_public_file(value: object) -> Path:
    """Check strict descriptors before an existing controller resolves paths."""
    _require(isinstance(value, dict) and {"path", "bytes", "sha256"} <= set(value)
             and isinstance(value["path"], str) and Path(value["path"]).is_absolute()
             and type(value["bytes"]) is int and 0 < value["bytes"] <= MAX_BYTES
             and _hex(value["sha256"]), "Strict public file binding required", "PUBLIC_FILE_DESCRIPTOR_REJECTED")
    path = Path(value["path"])
    _ordinary(path)
    _require(path.stat().st_size == value["bytes"], "Bound public file changed", "PUBLIC_FILE_LENGTH_DIFFER")
    _require(_sha256(path) == value["sha256"], "Bound public file changed", "PUBLIC_FILE_HASH_DIFFER")
    return path


def verify_assembled_release(handoff: Path, handoff_sha256: str, root: Path,
                             signed_build: Path, signed_build_sha256: str,
                             additions: list[dict], reconstructed: Path,
                             updater: Path, updater_sha256: str) -> dict:
    """Bind the existing seven-asset release to prepared bytes, read-only.

    Reuses the feed/asset controllers; neither runs Velopack nor verifies native
    wrapper trust or opaque installer contents. A copied target also matches a
    reconstructed ZIP: matching content is never proof the patch ran.
    """
    try:
        from scripts import release_226_tail as tail
        from scripts.release_226_feed import release_versions
    except ImportError:
        import release_226_tail as tail
        from release_226_feed import release_versions
    from costflow.services.package_content import package_content_digest

    context, loaded = verify_prepared_handoff(handoff, handoff_sha256, root)
    policy, receipt = loaded["policy"], loaded["readback"]
    version, previous = release_versions(policy["source"]["release_version"], "2.4.6")
    build = _json(signed_build, signed_build_sha256)
    _require(isinstance(build.get("assets"), list) and len(build["assets"]) == 7,
             "Exactly seven release assets required")
    bound_paths = [_bound_public_file(row) for row in build["assets"]]
    _require(len({str(path.resolve()).casefold() for path in bound_paths}) == 7
             and len({path.name.casefold() for path in bound_paths}) == 7,
             "Release asset paths or names overlap")
    previous_feed = _bound_public_file(build["previous_feed"])
    binding = build["binding"]
    _require(_same(binding, {
        "commit": policy["source"]["commit"], "tree": policy["source"]["tree"],
        "source_archive_path": context["source_archive"]["path"],
        "source_archive_sha256": context["source_archive"]["sha256"]}),
        "Assembly source archive/commit/tree differs")
    _require(build["signer_thumbprint"] == SIGNER["thumbprint"], "Assembly signer differs")
    gate = build["full_gate"]
    _require(gate.get("status") == "passed", "Assembly requires passed Gate, no inferred waiver")
    gate_path = Path(gate["path"])
    _require(gate_path.is_absolute(), "Explicit public Gate path required")
    _json(gate_path, gate["sha256"])
    _, _, assets, asset_set = tail._validate_signed_build(
        signed_build, release_version=version, previous_version=previous)
    by_label = {row["label"]: row for row in assets}
    _require(_hex(updater_sha256) and updater.name == "Update.exe"
             and _sha256(updater) == updater_sha256, "Selected shipping updater differs")
    _ordinary(reconstructed)
    _require(0 < reconstructed.stat().st_size <= MAX_BYTES
             and reconstructed.resolve() not in {path.resolve() for path in bound_paths}
             and reconstructed.resolve() != updater.resolve(),
             "Separate bounded reconstructed output required")
    full = verify_packaged_tree(receipt, Path(by_label["full_nupkg"]["path"]), "full_nupkg", additions)
    portable_layout = ("velopack_portable" if {"Squirrel.exe", "CostFlow_ExecutionStub.exe", "sq.version"}
                       <= set(_declared_inventory(receipt["files"])) else "portable")
    portable = verify_packaged_tree(receipt, Path(by_label["portable"]["path"]), portable_layout)
    with zipfile.ZipFile(Path(by_label["full_nupkg"]["path"])) as archive:
        baked = archive.read("lib/app/_internal/_baked_version.txt").decode().strip()
        nuspecs = [row for row in archive.infolist()
                   if "/" not in row.filename and row.filename.endswith(".nuspec")]
        _require(len(nuspecs) == 1 and 0 < nuspecs[0].file_size <= MAX_JSON,
                 "One bounded CostFlow NuGet identity required")
        import xml.etree.ElementTree as ET
        try:
            metadata = ET.fromstring(archive.read(nuspecs[0])).find("{*}metadata")
        except ET.ParseError:
            raise PreparationError("NuGet identity XML differs") from None
        _require(metadata is not None
                 and [item.text for item in metadata.findall("{*}id")] == ["CostFlow"]
                 and [item.text for item in metadata.findall("{*}version")] == [version],
                 "NuGet identity/version differs from frozen source")
    _require(baked == version, "Assembled baked version differs")
    feed = _json(Path(by_label["feed"]["path"]), by_label["feed"]["sha256"])
    _require(_same(feed["Assets"][0].get("ContentDigest"), full["content_digest"]),
             "Release feed full content digest differs")
    reconstructed_sha = _sha256(reconstructed)
    _require(package_content_digest(reconstructed) == full["content_digest"]
             and _sha256(reconstructed) == reconstructed_sha,
             "Reconstructed delta all-member content differs")
    # Fresh readback closes changes during verification, including non-ZIP
    # wrappers and the native result/handoff. This never grants release authority.
    verify_prepared_handoff(handoff, handoff_sha256, root)
    _json(signed_build, signed_build_sha256)
    for row in build["assets"]:
        _bound_public_file(row)
    _bound_public_file(build["previous_feed"])
    _json(gate_path, gate["sha256"])
    _require(_sha256(updater) == updater_sha256, "Updater changed during readback")
    _require(_sha256(reconstructed) == reconstructed_sha,
             "Reconstructed delta changed during readback")
    return {"schema": "costflow.prepared_assembly_readback.v1", "assembly_bindings_match": True,
            "source": policy["source"], "previous_version": previous, "asset_set_sha256": asset_set,
            "handoff_sha256": handoff_sha256, "signed_build_sha256": signed_build_sha256,
            "assets": assets, "previous_feed": {"path": str(previous_feed),
                "sha256": build["previous_feed"]["sha256"], "bytes": build["previous_feed"]["bytes"]},
            "full_nupkg": full, "portable": portable,
            "delta_readback": {"baseline_sha256": by_label["baseline_full_nupkg"]["sha256"],
                "delta_sha256": by_label["delta_nupkg"]["sha256"], "updater_sha256": updater_sha256,
                "reconstructed_sha256": reconstructed_sha, "content_digest": full["content_digest"],
                "all_members_match": True, "patch_execution_authenticated": False},
            "wrapper_signatures_verified": False, "installer_payload_verified": False,
            "tool_provenance_authenticated": False, "receipt_authenticated": False,
            "native_install_upgrade_rollback_qualified": False, **_disabled()}


NATIVE_REHEARSAL_OBJECTS = {
    "provider": "Microsoft Software Key Storage Provider", "store": "CurrentUser/My",
    "containers": ["CostFlowPrepared-Native-Owned-7f5708ba", "CostFlowPrepared-Native-Collision-7f5708ba"],
    "leaves": ["CN=CostFlow Native Owned TEST ONLY", "CN=CostFlow Native Collision TEST ONLY"],
    "rsa_bits": 2048, "validity_hours": 1, "max_simultaneous_named_keys": 2,
    "max_simultaneous_my_leaves": 2,
    "cleanup": "successful-creation-handles-only; no lookup deletion; uncertainty rejects",
}
NATIVE_REHEARSAL_FILES = {
    "scripts/Invoke-SigningNativeRehearsal.ps1", "scripts/Invoke-PreparedSigning.ps1",
    "scripts/release_signing_preflight.py", "tests/prepared_signing_ownership.ps1",
}
NATIVE_REHEARSAL_ACTIVATION = {
    "event": "push", "ref": "refs/heads/cloud/signing-native-ownership-activation-v4",
    "new_branch_only": True, "max_runs": 1, "max_attempts": 1,
    "allow_ref_recreation": False, "main_change": False,
}
NATIVE_PREFLIGHT_ACTIVATION = {
    **NATIVE_REHEARSAL_ACTIVATION,
    "ref": "refs/heads/cloud/signing-native-preflight-activation",
}


def verify_native_rehearsal(approval: dict, context: dict, root: Path, *, preflight_only: bool = False) -> dict:
    """Read-only authorization consistency; never allocate/import a native object."""
    activation = NATIVE_PREFLIGHT_ACTIVATION if preflight_only else NATIVE_REHEARSAL_ACTIVATION
    job = "native_approval_preflight" if preflight_only else "native_ownership_rehearsal"
    schema = ("costflow.native_signing_preflight_approval.v1" if preflight_only
              else "costflow.native_signing_rehearsal_approval.v2")
    approval_fields = {"schema", "enabled", "repository", "owner", "job", "runner", "max_minutes",
                       "implementation", "files", "phases", "objects", "zero_spend", "activation"}
    _require(isinstance(approval, dict) and set(approval) == approval_fields,
             "Native approval field set differs", "NATIVE_APPROVAL_FIELDS")
    for name, expected in {"schema": schema, "enabled": True, "repository": REPOSITORY,
                           "owner": "justintanghx", "job": job, "runner": "windows-2025",
                           "max_minutes": 5 if preflight_only else 15}.items():
        _require(_same(approval[name], expected), "Native approval field differs",
                 "NATIVE_APPROVAL_" + name.upper())
    context_fields = {"repository", "event", "actor", "triggering_actor", "attempt", "job", "ref",
                      "workflow_sha", "activation_sha", "push", "hosted", "os", "implementation"}
    _require(isinstance(context, dict) and set(context) == context_fields,
             "Native context field set differs", "NATIVE_CONTEXT_FIELDS")
    for name, expected in {"repository": REPOSITORY, "event": "push", "actor": "justintanghx",
                           "triggering_actor": "justintanghx", "attempt": 1, "job": job,
                           "hosted": "github-hosted", "os": "Windows", "ref": activation["ref"]}.items():
        _require(_same(context[name], expected), "Native context field differs",
                 "NATIVE_CONTEXT_" + name.upper())
    _require(_hex(context["workflow_sha"], 40), "Immutable workflow commit required",
             "NATIVE_WORKFLOW_SHA_FORMAT")
    _require(context["workflow_sha"] == context["activation_sha"], "Activation commit differs",
             "NATIVE_ACTIVATION_SHA_BINDING")
    _require(isinstance(approval["activation"], dict) and set(approval["activation"]) == set(activation),
             "Native activation field set differs", "NATIVE_ACTIVATION_FIELDS")
    for name, expected in activation.items():
        _require(_same(approval["activation"][name], expected), "Native activation field differs",
                 "NATIVE_ACTIVATION_" + name.upper())
    push = context["push"]
    expected_push = {"created": True, "deleted": False, "forced": False,
                     "before": "0" * 40, "after": context["activation_sha"]}
    _require(isinstance(push, dict) and set(push) == set(expected_push),
             "Push field set differs", "NATIVE_PUSH_FIELDS")
    for name, expected in expected_push.items():
        _require(_same(push[name], expected), "Initial non-force push field differs",
                 "NATIVE_PUSH_" + name.upper())
    implementation = approval["implementation"]
    _require(isinstance(implementation, dict) and set(implementation) == {"commit", "tree"},
             "Implementation field set differs", "NATIVE_IMPLEMENTATION_FIELDS")
    for name in ("commit", "tree"):
        _require(_hex(implementation[name], 40), "Immutable implementation identity required",
                 "NATIVE_IMPLEMENTATION_" + name.upper())
    _require(_same(context["implementation"], implementation), "Frozen native probe identity differs",
             "NATIVE_IMPLEMENTATION_BINDING")
    _require(_same(approval["objects"], NATIVE_REHEARSAL_OBJECTS),
             "Exact two synthetic identities required", "NATIVE_OBJECTS")
    _require(_same(approval["phases"], dict.fromkeys(("control_flow", "process_local", "persisted"),
                                                  not preflight_only)),
             "Exact phase scope required", "NATIVE_PHASES")
    _require(isinstance(approval["zero_spend"], dict)
             and set(approval["zero_spend"]) == {"approved", "evidence_sha256"},
             "Separate zero-spend evidence reference required", "NATIVE_ZERO_SPEND_FIELDS")
    _require(approval["zero_spend"]["approved"] is True
             and _hex(approval["zero_spend"]["evidence_sha256"]), "Zero-spend approval missing",
             "NATIVE_ZERO_SPEND_BINDING")
    _require(isinstance(approval["files"], dict) and set(approval["files"]) == NATIVE_REHEARSAL_FILES,
             "Native rehearsal file coverage differs", "NATIVE_SOURCE_FIELDS")
    for name in sorted(NATIVE_REHEARSAL_FILES):
        expected = approval["files"][name]
        _require(_hex(expected), "Native source hash format differs", "NATIVE_SOURCE_HASH_FORMAT")
        path = root / name
        _ordinary(path)
        _require(0 < path.stat().st_size <= MAX_JSON, "Native source size limit exceeded",
                 "NATIVE_SOURCE_SIZE_LIMIT")
        _require(_sha256(path) == expected, "Native rehearsal bytes differ", "NATIVE_SOURCE_SHA256")
    return {"native_rehearsal_approval_consistent": not preflight_only,
            "native_preflight_approval_consistent": preflight_only,
            "external_spend_evidence_authenticated": False,
            **_disabled()}


def _public_native_file(path: Path, name: str, expected: object) -> dict:
    """Fixed public-file names only; never output bytes, paths or exception payloads."""
    result = {"file": name, "expected_sha256": expected if _hex(expected) else None,
              "actual_sha256": None, "line_endings": None, "bytes": None,
              "sha256_matches": False, "reason_code": "PUBLIC_FILE_UNAVAILABLE"}
    try:
        _ordinary(path)
        _require(0 < path.stat().st_size <= MAX_JSON, "Public source size limit exceeded",
                 "PUBLIC_FILE_SIZE_LIMIT")
        with path.open("rb") as stream:
            raw = stream.read(MAX_JSON + 1)
        _require(0 < len(raw) <= MAX_JSON, "Public source size limit exceeded", "PUBLIC_FILE_SIZE_LIMIT")
        crlf = raw.count(b"\r\n")
        lf = raw.count(b"\n") - crlf
        cr = raw.count(b"\r") - crlf
        endings = [label for label, count in (("CRLF", crlf), ("LF", lf), ("CR", cr)) if count]
        actual = hashlib.sha256(raw).hexdigest()
        result.update(actual_sha256=actual, line_endings=endings[0] if len(endings) == 1
                      else "mixed" if endings else "none", bytes=len(raw),
                      sha256_matches=_hex(expected) and actual == expected, reason_code="PUBLIC_FILE_READ")
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
        result["reason_code"] = _rejection_code(error)
    return result


def _native_public_diagnostics(approval_path: Path | None, approval_sha256: str | None,
                               root: Path | None, approval: dict | None,
                               workflow_hashes: dict | None = None) -> list[dict]:
    rows = []
    # This argument is an explicitly selected public JSON, never private material.
    if approval_path is not None and approval_path.name == "cloud_signing_native_approval.json":
        rows.append(_public_native_file(approval_path, "scripts/cloud_signing_native_approval.json",
                                        approval_sha256))
    if root is not None:
        files = approval.get("files", {}) if isinstance(approval, dict) else {}
        for name in sorted(NATIVE_REHEARSAL_FILES):
            expected = files.get(name) if isinstance(files, dict) else None
            origin = "hash-checked approval" if _hex(expected) else "unavailable"
            if not _hex(expected) and workflow_hashes is not None:
                expected = workflow_hashes[name]
                origin = "workflow argument; authentication external"
            row = _public_native_file(root / name, name, expected)
            row["expected_source"] = origin
            rows.append(row)
    return rows


def _rejection_code(error: Exception) -> str:
    if isinstance(error, PreparationError):
        return error.code
    for category, code in ((FileNotFoundError, "FILE_MISSING"), (PermissionError, "FILE_ACCESS_DENIED"),
                           (UnicodeError, "JSON_ENCODING"), (json.JSONDecodeError, "JSON_SYNTAX"),
                           (RecursionError, "JSON_DEPTH_LIMIT"), (OSError, "FILE_IO_ERROR"),
                           (TypeError, "INPUT_TYPE_ERROR"), (KeyError, "INPUT_FIELD_MISSING"),
                           (AttributeError, "INPUT_SHAPE_ERROR")):
        if isinstance(error, category):
            return code
    return "PREPARATION_REJECTED"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    parser.add_argument("mode", choices=("input", "intake", "package", "setup-bundle", "inno-payload", "assembly", "assembly-plan", "readback", "approval", "prepare", "cms", "publication",
                                        "native-rehearsal", "native-preflight"))
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--policy-sha256")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--artifact-root", type=Path, required=True)
    parser.add_argument("--source-archive", type=Path)
    parser.add_argument("--unsigned-manifest", type=Path)
    parser.add_argument("--unsigned-manifest-sha256")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--approval-sha256")
    parser.add_argument("--context", type=Path)
    parser.add_argument("--context-sha256")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--artifact", type=Path)
    parser.add_argument("--build-evidence", type=Path)
    parser.add_argument("--build-metadata", type=Path)
    parser.add_argument("--target", action="append")
    parser.add_argument("--result", type=Path)
    parser.add_argument("--build-selection", type=Path)
    parser.add_argument("--package", type=Path)
    parser.add_argument("--velopack-setup", type=Path)
    parser.add_argument("--public-ca", type=Path)
    parser.add_argument("--install-script", type=Path)
    parser.add_argument("--layout", choices=("update", "portable", "velopack_portable", "full_nupkg"))
    parser.add_argument("--additions", type=Path)
    parser.add_argument("--additions-sha256")
    parser.add_argument("--updater", type=Path)
    parser.add_argument("--updater-sha256")
    parser.add_argument("--diagnostic-source-sha256", help="Fixed public source hashes for diagnostics only")
    try:
        args = parser.parse_args(argv)
    except argparse.ArgumentError:
        print(json.dumps({"error": "Signing preparation arguments rejected", "reason_code": "CLI_ARGUMENTS",
                          **_disabled()}, sort_keys=True))
        return 2
    native_mode = args.mode in {"native-rehearsal", "native-preflight"}
    approval = None
    workflow_hashes = None
    stage = "arguments"
    try:
        if native_mode:
            _require(all(isinstance(value, Path) for value in (args.approval, args.context, args.artifact_root)),
                     "Explicit public approval, context and source root required", "NATIVE_ARGUMENTS")
            if args.diagnostic_source_sha256 is not None:
                workflow_hashes = json.loads(args.diagnostic_source_sha256, object_pairs_hook=_unique_object,
                                             parse_constant=_nonfinite_json)
                _require(isinstance(workflow_hashes, dict) and set(workflow_hashes) == NATIVE_REHEARSAL_FILES
                         and all(_hex(value) for value in workflow_hashes.values()),
                         "Fixed diagnostic source hash set required", "NATIVE_DIAGNOSTIC_HASHES")
            stage = "approval_file"
            approval = _json(args.approval, args.approval_sha256)
            stage = "context_file"
            _ordinary(args.context)
            _require(0 < args.context.stat().st_size <= MAX_JSON, "Manifest size limit exceeded",
                     "JSON_SIZE_LIMIT")
            context = _json(args.context, _sha256(args.context))
            stage = "approval_and_context"
            result = verify_native_rehearsal(approval, context, args.artifact_root,
                                            preflight_only=args.mode == "native-preflight")
            result.update(reason_code="OK", validation_stage="complete",
                          diagnostic_expectations_authenticated=False,
                          public_files=_native_public_diagnostics(args.approval, args.approval_sha256,
                                                                 args.artifact_root, approval, workflow_hashes))
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.mode == "cms":
            # Reuse the existing diagnostic PE parser without calling its native
            # trust/diagnostic runner. Public PKCS7 only, never candidate execution.
            try:
                from scripts.cloud_windows_signature import _cms_payload
            except ImportError:
                from cloud_windows_signature import _cms_payload
            _ordinary(args.artifact_root)
            print(base64.b64encode(_cms_payload(args.artifact_root)).decode("ascii"))
            return 0
        if args.mode == "setup-bundle":
            _require(isinstance(args.package, Path), "Explicit frozen full package required")
            print(json.dumps(verify_velopack_setup_bound(args.artifact_root, args.package), sort_keys=True))
            return 0
        if args.mode == "inno-payload":
            _require(all(isinstance(path, Path) for path in (args.velopack_setup, args.public_ca,
                      args.install_script, args.package)), "Exact public FullSetup inputs required")
            print(json.dumps(verify_inno_payload_bound(args.artifact_root, args.velopack_setup,
                  args.public_ca, args.install_script, args.package), sort_keys=True))
            return 0
        if args.mode in {"assembly", "assembly-plan"}:
            _require(all(isinstance(value, Path) for value in (
                args.context, args.manifest, args.additions, args.package, args.updater)),
                "Explicit handoff, seven-asset manifest, metadata, reconstruction and updater required")
            additions = _json(args.additions, args.additions_sha256)["files"]
            result = verify_assembled_release(args.context, args.context_sha256, args.artifact_root,
                args.manifest, args.manifest_sha256, additions, args.package,
                args.updater, args.updater_sha256)
            if args.mode == "assembly-plan":
                try:
                    from scripts.release_226_canary import plan_prepared_upgrade
                except ImportError:
                    from release_226_canary import plan_prepared_upgrade
                result["native_fixture_plan"] = plan_prepared_upgrade(result)
            print(json.dumps(result, sort_keys=True))
            return 0
        policy = _json(args.policy, args.policy_sha256)
        if args.mode == "prepare":
            build = _json(args.build_metadata, _sha256(args.build_metadata))
            result = prepare_input(policy, build, args.artifact_root, args.source_archive,
                                   args.build_evidence, args.target or [])
            print(json.dumps(result, sort_keys=True))
            return 0
        manifest = _json(args.manifest, args.manifest_sha256)
        if args.mode == "input":
            _require(args.source_archive is not None, "Explicit frozen source archive required")
            result = verify_input(policy, manifest, args.artifact_root, args.source_archive)
        elif args.mode == "intake":
            _require(args.manifest == args.artifact_root / "unsigned.json", "Exact intake manifest required")
            build, run, artifact = [_json(path, _sha256(path))
                                   for path in (args.build_selection, args.run, args.artifact)]
            result = verify_intake(policy, manifest, args.artifact_root, build, run, artifact)
        elif args.mode == "approval":
            approval = _json(args.approval, args.approval_sha256)
            _require(approval["policy_sha256"] == args.policy_sha256
                     and approval["unsigned_manifest_sha256"] == args.manifest_sha256,
                     "Owner approval policy/input hashes differ")
            context, run, artifact = [
                _json(path, _sha256(path)) for path in (args.context, args.run, args.artifact)]
            result = verify_approval(policy, manifest, approval, args.artifact_root, context, run, artifact)
        else:
            _require(args.unsigned_manifest is not None, "Explicit approved unsigned manifest required")
            unsigned = _json(args.unsigned_manifest, args.unsigned_manifest_sha256 or "")
            if args.mode == "publication":
                native_result = _json(args.result, _sha256(args.result))
                result = verify_publication(policy, manifest, args.artifact_root, unsigned,
                    args.unsigned_manifest_sha256 or "", native_result,
                    args.approval_sha256 or "", args.manifest_sha256 or "")
            elif args.mode == "package":
                verify_readback(policy, manifest, args.artifact_root, unsigned,
                                args.unsigned_manifest_sha256 or "")
                additions = _json(args.additions, args.additions_sha256)["files"] if args.additions else None
                result = verify_packaged_tree(manifest, args.package, args.layout, additions)
            else:
                result = verify_readback(policy, manifest, args.artifact_root, unsigned,
                                         args.unsigned_manifest_sha256 or "")
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, zipfile.BadZipFile) as error:
        result = {"error": "Signing preparation rejected; check policy, binding and bytes",
                  "reason_code": _rejection_code(error), **_disabled()}
        if native_mode:
            result.update(native_rehearsal_approval_consistent=False, native_preflight_approval_consistent=False,
                          validation_stage=stage,
                          diagnostic_expectations_authenticated=False,
                          public_files=_native_public_diagnostics(args.approval, args.approval_sha256,
                                                                 args.artifact_root, approval,
                                                                 workflow_hashes if isinstance(workflow_hashes, dict)
                                                                 and set(workflow_hashes) == NATIVE_REHEARSAL_FILES
                                                                 and all(_hex(value) for value in workflow_hashes.values())
                                                                 else None))
        print(json.dumps(result, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Historical-only hosted Windows infrastructure diagnostic, disabled by default.

This profile may observe untrusted native policy for cryptographically verified
historical bytes. It never changes or satisfies cloud_windows_acceptance's native
Valid gate. No UI action other than closing an exact owned window is performed.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import datetime
import hashlib
import http.server
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import cloud_dev, cloud_release_assets  # noqa: E402
from scripts import cloud_windows_acceptance as acceptance  # noqa: E402
from scripts import cloud_windows_signature as signatures  # noqa: E402

SCHEMA = "costflow.historical_windows_diagnostic.v1"
PROOF_SCHEMA = "costflow.historical_public_signature_proof.v1"
PRODUCT_SOURCE = "095e488d85ac9c5540d8383992054922af42d2c0"
ROOT_SHA256 = "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9"
ROOT_SHA1 = "87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4"
CONFIRM = "RUN ONE HISTORICAL COSTFLOW WINDOWS INFRASTRUCTURE DIAGNOSTIC"
MAX_RECEIPT = 1024 * 1024
FIXTURE_PATH = "tests/fixtures/cloud_windows_historical_246/inputs.zip"
CANONICAL_SHA256 = "d27346f7dcaa1f47aca5088212176098134093df56bfe0be2e3c78fbca092711"
PROOF_SHA256 = "2104a5719387af3935d61529c7b1e8c0021ed25717d769daa7cf5e40edd144e0"
FIXTURE_MEMBERS = {"freeze.json", "acquisition.json", "public-proof.json", "canonical-public-evidence-246.json"}
CHECKS = {"pe_image_digest_verified", "cms_content_digest_verified", "signer_signature_verified",
          "timestamp_imprint_signature_verified"}
ROLE_IDS = {"setup": 598034903, "full": 598034912}
SETUP_PACKAGE_OFFSET = 4461568
PROVENANCE_CODES = {"full.bound_before", "full.bound_after", "package.images_directory", "package.open",
                    "package.manifest", "image.member", "image.extract", "updater.member", "updater.extract",
                    "setup.embedded_package"}
PROVENANCE_CODES.update(role + "." + stage for role in ("image", "updater", "setup")
                        for stage in ("bound_before", "cms_payload", "cms_verify", "cms_policy", "native_trust",
                                      "bound_after", "chain.root_decode", "chain.root_identity", "chain.root_signature",
                                      "chain.root_constraints", "chain.leaf_identity", "chain.leaf_signature",
                                      "chain.leaf_constraints", "chain.validity", "chain.eku"))
SECURITY_PROCESSES = {"consent.exe", "smartscreen.exe", "securityhealthhost.exe", "logonui.exe"}


def json_file(path: Path, limit: int) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise RuntimeError("Bounded literal JSON file required")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError("JSON object required")
    return value


def validate(freeze: Path, sha256: str, acquired: Path | None = None) -> dict:
    if (not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None
            or freeze.is_symlink() or not freeze.is_file() or freeze.stat().st_size > 64 * 1024
            or freeze.resolve() != freeze.absolute()):
        raise RuntimeError("Bounded literal freeze and exact SHA required")
    if acceptance.digest(freeze) != sha256:
        raise RuntimeError("Historical diagnostic freeze SHA mismatch")
    value = json_file(freeze, 64 * 1024)
    if (set(value) != {"schema", "ready", "source", "product_source", "assets"}
            or value.get("schema") != SCHEMA or value.get("ready") is not True
            or value.get("product_source") != PRODUCT_SOURCE
            or not isinstance(value.get("assets"), dict)
            or set(value["assets"]) != {"setup", "full", "proof"}):
        raise RuntimeError("Separate exact historical profile required")
    source = value.get("source")
    if (not isinstance(source, dict) or set(source) != {"commit", "tree"}
            or any(not isinstance(x, str) or re.fullmatch(r"[0-9a-f]{40}", x) is None
                   for x in source.values())):
        raise RuntimeError("Exact diagnostic harness source required")
    if acquired is not None and (acquired.is_symlink() or not acquired.is_dir()
                                 or acquired.resolve() != acquired.absolute()):
        raise RuntimeError("Literal acquired asset directory required")
    files = {}
    for role, row in value["assets"].items():
        if role in ROLE_IDS:
            known = cloud_release_assets.known_asset(ROLE_IDS[role])
            if row != {"name": known["name"], "bytes": known["bytes"], "sha256": known["sha256"]}:
                raise RuntimeError("Historical artifact differs from immutable inventory")
        elif not isinstance(row, dict) or type(row.get("bytes")) is not int or row["bytes"] > 64 * 1024:
            raise RuntimeError("Small public proof required")
        files[role] = acceptance.bound_file(acquired if role in ROLE_IDS and acquired is not None
                                            else freeze.parent, row)
    proof = validate_proof(json_file(files["proof"], 64 * 1024), value["assets"])
    return {"freeze": value, "freeze_sha256": sha256, "files": files, "proof": proof}


def validate_proof(proof: dict, assets: dict) -> dict:
    if (set(proof) != {"schema", "product_source", "root_der_base64", "files"}
            or proof.get("schema") != PROOF_SCHEMA or proof.get("product_source") != PRODUCT_SOURCE
            or not isinstance(proof.get("files"), dict)
            or set(proof["files"]) != {"setup", "image", "updater"}):
        raise RuntimeError("Actual historical public inspection proof required")
    for row in proof["files"].values():
        if (not isinstance(row, dict) or set(row) != {"bytes", "sha256", *CHECKS}
                or type(row.get("bytes")) is not int or not 0 < row["bytes"] <= signatures.MAX_FILE_BYTES
                or not isinstance(row.get("sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None
                or any(row.get(check) is not True for check in CHECKS)):
            raise RuntimeError("Every executed PE needs exact positive external cryptographic proof")
    if any(proof["files"]["setup"][key] != assets["setup"][key] for key in ("bytes", "sha256")):
        raise RuntimeError("Public proof not bound to exact Setup")
    encoded = proof.get("root_der_base64")
    if not isinstance(encoded, str) or not 0 < len(encoded) <= 24 * 1024:
        raise RuntimeError("Pinned public root DER required")
    try:
        der = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise RuntimeError("Invalid public root encoding") from None
    if len(der) > 16 * 1024 or hashlib.sha256(der).hexdigest() != ROOT_SHA256:
        raise RuntimeError("Public root fingerprint mismatch")
    return proof


def package_manifest(archive: zipfile.ZipFile) -> dict:
    """Reject prerequisites before Setup can download or install any runtime."""
    entries = [entry for entry in archive.infolist() if entry.filename.endswith(".nuspec")]
    if len(entries) != 1 or entries[0].file_size > 64 * 1024:
        raise RuntimeError("One bounded historical package manifest required")
    tree = ET.fromstring(archive.read(entries[0]))
    fields = {}
    for node in tree.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if name in {"id", "version", "mainExe", "runtimeDependencies"}:
            if name in fields:
                raise RuntimeError("Ambiguous historical package metadata")
            fields[name] = (node.text or "").strip()
    if any(fields.get(key) != value for key, value in
           {"id": "CostFlow", "version": "2.4.6", "mainExe": "CostFlow.exe"}.items()):
        raise RuntimeError("Historical package identity mismatch")
    if fields.get("runtimeDependencies"):
        raise RuntimeError("Runtime prerequisite installation is outside diagnostic scope")
    return {"id": "CostFlow", "version": "2.4.6", "mainExe": "CostFlow.exe",
            "runtime_dependencies": "none"}


def installed_version(path: Path) -> str:
    version = ET.parse(path).findtext(".//{*}version")
    if version != "2.4.6":
        raise RuntimeError("Historical installed version mismatch")
    return version


def repository_fixture(checkout: Path, commit: str, tree: str, blob: str, sha256: str,
                       freeze_sha256: str, acquisition_sha256: str, source: dict, output: str) -> dict:
    """Bind a separate immutable fixture checkout, then extract four public inputs."""
    if (any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None
            for value in (commit, tree, blob))
            or any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
                   for value in (sha256, freeze_sha256, acquisition_sha256))
            or checkout.is_symlink() or not checkout.is_dir() or checkout.resolve() != checkout.absolute()
            or checkout == ROOT or ROOT in checkout.parents or checkout in ROOT.parents):
        raise RuntimeError("Separate literal fixture checkout and exact immutable pins required")
    print('{"historical_fixture":"source.before"}', file=sys.stderr, flush=True)
    cloud_dev.check_source(source["commit"], source["tree"])

    def git(*args):
        phase = {("rev-parse", "--show-toplevel"): "fixture.root",
                 ("rev-parse", "HEAD"): "fixture.commit",
                 ("rev-parse", "HEAD^{tree}"): "fixture.tree",
                 ("rev-parse", f"HEAD:{FIXTURE_PATH}"): "fixture.blob",
                 ("status", "--porcelain", "--untracked-files=normal"): "fixture.clean"}[args]
        return cloud_dev.git_preflight(checkout, *args, phase=phase, env=environment()).strip()

    if (Path(git("rev-parse", "--show-toplevel")).resolve() != checkout
            or git("rev-parse", "HEAD") != commit or git("rev-parse", "HEAD^{tree}") != tree
            or git("status", "--porcelain", "--untracked-files=normal")
            or git("rev-parse", f"HEAD:{FIXTURE_PATH}") != blob):
        raise RuntimeError("Fixture repository identity or clean state mismatch")
    bundle = checkout / FIXTURE_PATH
    if (bundle.is_symlink() or not bundle.is_file() or bundle.resolve() != bundle.absolute()
            or bundle.stat().st_size > 128 * 1024):
        raise RuntimeError("One bounded literal public fixture bundle required")
    print('{"historical_fixture":"bundle.hashes"}', file=sys.stderr, flush=True)
    payload = bundle.read_bytes()
    git_blob = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()  # noqa: S324
    if hashlib.sha256(payload).hexdigest() != sha256 or git_blob != blob:
        raise RuntimeError("Fixture bundle content or Git blob mismatch")
    print('{"historical_fixture":"bundle.members"}', file=sys.stderr, flush=True)
    with zipfile.ZipFile(bundle) as archive:
        entries = archive.infolist()
        if (len(entries) != 4 or {entry.filename for entry in entries} != FIXTURE_MEMBERS
                or any(entry.file_size > 64 * 1024 or entry.compress_type != zipfile.ZIP_STORED
                       or entry.flag_bits & 1 for entry in entries)):
            raise RuntimeError("Exactly four bounded uncompressed public JSON inputs required")
        contents = {entry.filename: archive.read(entry) for entry in entries}
    expected = {"freeze.json": freeze_sha256, "acquisition.json": acquisition_sha256,
                "public-proof.json": PROOF_SHA256, "canonical-public-evidence-246.json": CANONICAL_SHA256}
    if any(hashlib.sha256(contents[name]).hexdigest() != digest for name, digest in expected.items()):
        raise RuntimeError("Frozen public input hash mismatch")
    freeze = json.loads(contents["freeze.json"])
    acquisition = json.loads(contents["acquisition.json"])
    proof = json.loads(contents["public-proof.json"])
    if (not isinstance(freeze, dict) or set(freeze) != {"schema", "ready", "source", "product_source", "assets"}
            or freeze.get("schema") != SCHEMA or freeze.get("ready") is not True
            or freeze.get("product_source") != PRODUCT_SOURCE or freeze.get("source") != source
            or acquisition.get("source") != source or acquisition.get("ready") is not True):
        raise RuntimeError("Public inputs must bind exact frozen execution source")
    plan = cloud_release_assets.plan_assets(acquisition)
    known = [cloud_release_assets.known_asset(asset_id) for asset_id in ROLE_IDS.values()]
    assets = {role: {key: row[key] for key in ("name", "bytes", "sha256")}
              for role, row in zip(ROLE_IDS, known, strict=True)}
    assets["proof"] = {"name": "public-proof.json", "bytes": len(contents["public-proof.json"]),
                       "sha256": PROOF_SHA256}
    if plan["assets"] != known or freeze.get("assets") != assets:
        raise RuntimeError("Only the exact two historical assets and public proof are permitted")
    validate_proof(proof, assets)
    if acceptance.digest(bundle) != sha256 or git("status", "--porcelain", "--untracked-files=normal"):
        raise RuntimeError("Fixture changed during input validation")
    target = Path(output).absolute()
    if target == checkout or checkout in target.parents or target.resolve() != target:
        raise RuntimeError("Extracted inputs must remain outside the fixture checkout")
    print('{"historical_fixture":"extract"}', file=sys.stderr, flush=True)
    destination = cloud_dev.fresh_output(output)
    for name, content in contents.items():
        (destination / name).write_bytes(content)
    print('{"historical_fixture":"source.after"}', file=sys.stderr, flush=True)
    cloud_dev.check_source(source["commit"], source["tree"])
    return {"prepared": True, "fixture_commit": commit, "fixture_tree": tree, "fixture_blob": blob,
            "fixture_sha256": sha256, "source": source, "network_executed": False,
            "windows_executed": False, "release_qualified": False}


class ProvenanceFailure(RuntimeError):
    """Receipt-safe failure; raw provider, filesystem and child messages are omitted."""

    def __init__(self, code: str, kind: str, process: dict | None = None):
        super().__init__(f"Historical public provenance blocked: {code}")
        self.receipt = {"code": code, "exception_kind": kind}
        if process is not None:
            self.receipt["subprocess"] = process


def provenance_check(checks: dict, code: str, operation):
    """Persist the last started check before calling a provider or opening a file."""
    if code not in PROVENANCE_CODES:
        raise RuntimeError("Fixed historical provenance code required")
    entry = checks[code] = {"state": "start"}
    print(json.dumps({"historical_provenance": code, "state": "start"}), file=sys.stderr, flush=True)
    started = time.monotonic()
    try:
        value = operation()
    except ProvenanceFailure:
        entry["state"] = "failed"
        raise
    except Exception as exc:
        kind = next((name for name in ("PermissionError", "FileNotFoundError", "OSError", "RuntimeError",
                                     "ValueError", "TypeError") if type(exc).__name__ == name), "other")
        process = exc.process if isinstance(exc, signatures.SignatureDiagnosticError) else None
        failure_code = exc.code if isinstance(exc, (signatures.SignatureDiagnosticError,
                                                    signatures.SignatureFormatError)) else code
        entry.update(state="failed", error_code=failure_code, exception_kind=kind)
        if process is not None:
            entry["subprocess"] = process
        if isinstance(exc, signatures.SignatureFormatError):
            entry["parser"] = exc.metadata
        if isinstance(exc, OSError):
            entry["os_error"] = {name: value for name in ("errno", "winerror")
                                 if type(value := getattr(exc, name, None)) is int and -(2 ** 31) <= value < 2 ** 32}
        print(json.dumps({"historical_provenance": code, "state": "failed", "error_code": failure_code}),
              file=sys.stderr, flush=True)
        failure = ProvenanceFailure(failure_code, kind, process)
        failure.receipt["check"] = code
        for name in ("parser", "os_error"):
            if name in entry:
                failure.receipt[name] = entry[name]
        raise failure from None
    finally:
        entry["elapsed_ms"] = min(2147483647, max(0, round((time.monotonic() - started) * 1000)))
    entry["state"] = "complete"
    print(json.dumps({"historical_provenance": code, "state": "complete"}), file=sys.stderr, flush=True)
    return value


def _public_chain(payload: bytes, proof: dict, checks: dict, role: str) -> dict:
    """Verify the actual issued leaf against a pinned public root, in memory only."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
    from cryptography.x509.oid import ExtendedKeyUsageOID

    def read_root():
        der = base64.b64decode(proof["root_der_base64"], validate=True)
        return der, x509.load_der_x509_certificate(der)

    root_der, root = provenance_check(checks, role + ".chain.root_decode", read_root)

    def root_identity():
        if (root.public_bytes(Encoding.DER) != root_der
                or root.fingerprint(hashes.SHA256()).hex() != ROOT_SHA256
                or root.fingerprint(hashes.SHA1()).hex().upper() != ROOT_SHA1):
            raise RuntimeError("Public root DER identity invalid")

    provenance_check(checks, role + ".chain.root_identity", root_identity)
    provenance_check(checks, role + ".chain.root_signature", lambda: root.verify_directly_issued_by(root))

    def root_constraints():
        constraints = root.extensions.get_extension_for_class(x509.BasicConstraints).value
        usage = root.extensions.get_extension_for_class(x509.KeyUsage).value
        if not constraints.ca or constraints.path_length != 1 or not usage.key_cert_sign:
            raise RuntimeError("Pinned root constraints invalid")

    provenance_check(checks, role + ".chain.root_constraints", root_constraints)

    def select_leaf():
        leaves = [cert for cert in pkcs7.load_der_pkcs7_certificates(payload)
                  if cert.fingerprint(hashes.SHA1()).hex().upper() == signatures.SIGNER]
        if len(leaves) != 1:
            raise RuntimeError("Pinned historical publisher missing or ambiguous")
        return leaves[0]

    leaf = provenance_check(checks, role + ".chain.leaf_identity", select_leaf)
    provenance_check(checks, role + ".chain.leaf_signature", lambda: leaf.verify_directly_issued_by(root))

    def leaf_constraints():
        try:
            ca = leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        except x509.ExtensionNotFound:
            # RFC5280 4.2.1.9: absence confers no certificate-signing authority.
            ca = False
        usage = leaf.extensions.get_extension_for_class(x509.KeyUsage).value
        if ca or usage.key_cert_sign or not usage.digital_signature:
            raise RuntimeError("Publisher leaf constraints invalid")

    provenance_check(checks, role + ".chain.leaf_constraints", leaf_constraints)

    def validity():
        now = datetime.datetime.now(datetime.UTC)
        for cert in (root, leaf):
            if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
                raise RuntimeError("Public certificate outside current validity")

    provenance_check(checks, role + ".chain.validity", validity)

    def eku():
        for cert in (root, leaf):
            usage = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
            if ExtendedKeyUsageOID.CODE_SIGNING not in usage:
                raise RuntimeError("Public code signing EKU required")

    provenance_check(checks, role + ".chain.eku", eku)
    return {"issued_leaf_signature": True, "root_self_signature": True,
            "pinned_root_sha256": ROOT_SHA256, "pinned_signer_sha1": signatures.SIGNER,
            "current_validity": True, "revocation": "not-checked", "os_store_trust": "not-implied"}


def public_chain(payload: bytes, proof: dict, *, checks: dict | None = None, role: str = "image") -> dict:
    if role not in {"image", "updater", "setup"}:
        raise RuntimeError("Known historical PE role required")
    try:
        return _public_chain(payload, proof, {} if checks is None else checks, role)
    except Exception:
        if checks is not None:
            raise
        raise RuntimeError("Pinned historical public chain verification failed") from None


def assess(path: Path, identity: dict, proof: dict, *, checks: dict | None = None, role: str = "image") -> dict:
    if role not in {"image", "updater", "setup"}:
        raise RuntimeError("Known historical PE role required")
    checks = {} if checks is None else checks
    provenance_check(checks, role + ".bound_before",
                     lambda: signatures._bound_file(path, identity["bytes"], identity["sha256"]))
    payload = provenance_check(checks, role + ".cms_payload", lambda: signatures._cms_payload(path))
    chain = public_chain(payload, proof, checks=checks, role=role)
    process = {}
    cms = provenance_check(checks, role + ".cms_verify",
                           lambda: signatures._cms_assessment(payload, diagnostics=process))
    checks[role + ".cms_verify"]["subprocess"] = process

    def cms_policy():
        if (cms["cms_signature"] is not True or cms["code_signing_eku"] is not True
                or cms["signer_thumbprint"] != signatures.SIGNER):
            raise RuntimeError("Historical CMS signature invalid")

    provenance_check(checks, role + ".cms_policy", cms_policy)
    native = provenance_check(checks, role + ".native_trust", lambda: signatures._native_trust(path))
    checks[role + ".native_trust"]["result"] = native
    provenance_check(checks, role + ".bound_after",
                     lambda: signatures._bound_file(path, identity["bytes"], identity["sha256"]))
    return {"sha256": identity["sha256"], "bytes": identity["bytes"], "public_chain": chain,
            "cms_signature_rechecked": True, "pe_image_binding": "external-byte-bound-proof",
            "timestamp_imprint_signature": "external-byte-bound-proof",
            "native_os_trust": native, "release_gate_satisfied": False}


def verify_public_provenance(context: dict, root: Path, result: dict) -> None:
    """Read and verify all three public PEs; never execute packaged code or touch profiles."""
    files, proof = context["files"], context["proof"]
    checks = result["provenance_checks"]
    images = root / "public-images"
    provenance_check(checks, "package.images_directory", lambda: images.mkdir())
    full = context["freeze"]["assets"]["full"]

    def bound_full():
        return signatures._bound_file(files["full"], full["bytes"], full["sha256"])

    provenance_check(checks, "full.bound_before", bound_full)
    with provenance_check(checks, "package.open", lambda: zipfile.ZipFile(files["full"])) as archive:
        result["steps"]["public_provenance"] = {
            "package_manifest": provenance_check(checks, "package.manifest", lambda: package_manifest(archive))}
        for role, member in {"image": "lib/app/CostFlow.exe", "updater": "lib/app/Squirrel.exe"}.items():
            def select_member(member=member, role=role):
                entries = [x for x in archive.infolist() if x.filename == member]
                if len(entries) != 1 or entries[0].file_size != proof["files"][role]["bytes"]:
                    raise RuntimeError("Exact historical package PE proof mismatch")
                return entries[0]

            entry = provenance_check(checks, role + ".member", select_member)
            target = images / (role + ".exe")

            def extract(entry=entry, target=target):
                with archive.open(entry) as incoming, target.open("xb") as outgoing:
                    while chunk := incoming.read(1024 * 1024):
                        outgoing.write(chunk)

            provenance_check(checks, role + ".extract", extract)
            result["steps"]["public_provenance"][role] = assess(
                target, proof["files"][role], proof, checks=checks, role=role)
    provenance_check(checks, "full.bound_after", bound_full)
    result["steps"]["public_provenance"]["setup"] = assess(
        files["setup"], proof["files"]["setup"], proof, checks=checks, role="setup")

    def embedded_package():
        with files["setup"].open("rb") as stream:
            stream.seek(SETUP_PACKAGE_OFFSET)
            remaining = full["bytes"]
            digest = hashlib.sha256()
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise RuntimeError("Setup embedded package incomplete")
                digest.update(chunk)
                remaining -= len(chunk)
        if digest.hexdigest() != full["sha256"]:
            raise RuntimeError("Setup embedded historical package binding invalid")

    provenance_check(checks, "setup.embedded_package", embedded_package)


def environment() -> dict:
    allowed = {"path", "systemroot", "windir", "pathext", "temp", "tmp", "userprofile",
               "appdata", "localappdata", "comspec", "programfiles", "programfiles(x86)",
               "programw6432", "github_actions", "runner_os", "github_run_attempt"}
    result = {k: v for k, v in os.environ.items() if k.casefold() in allowed}
    result.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", WINAPP_CLI_UPDATE_CHECK="0")
    return result


PROBE_SCHEMA = "costflow.historical_native_probe.v1"
PROBE_PHASES = {"python", "locks", "host", "ownership_before", "source_before", "imports", "seed_settings",
                "cache_open", "cache_protect", "cache_unprotect", "settings_readback", "marker",
                "source_after", "ownership_after", "complete"}
PROBE_EXCEPTION_KINDS = {"RuntimeError", "OSError", "ValueError", "ImportError", "ModuleNotFoundError",
                         "PermissionError", "FileNotFoundError", "ReadCacheProtectionError", "other"}
CHILD_CODES = {"child.start_failed", "child.timeout", "child.output_limit", "child.exit", "child.json_invalid",
               "child.probe_failed"}


class HistoricalChildFailure(RuntimeError):
    def __init__(self, code: str, receipt: dict):
        if code not in CHILD_CODES:
            raise ValueError("Fixed child diagnostic code required")
        clean = {}
        for key, value in receipt.items():
            if ((key == "role" and value in ("probe", "uia"))
                    or (key == "timed_out" and type(value) is bool)
                    or (key == "timeout_seconds" and type(value) is int and 1 <= value <= 120)
                    or (key == "exit_code" and (value is None or type(value) is int and -(2 ** 31) <= value < 2 ** 32))
                    or (key in {"stdout_bytes", "stderr_bytes"} and type(value) is int and 0 <= value < 2 ** 63)
                    or (key == "probe_phase" and isinstance(value, str) and value in PROBE_PHASES)
                    or (key == "exception_kind" and isinstance(value, str) and value in PROBE_EXCEPTION_KINDS)
                    or (key == "os_error" and (value is None or type(value) is int and 0 <= value < 2 ** 32))):
                clean[key] = value
        self.receipt = {"diagnostic_code": code, "child_process": clean}
        super().__init__(code)


def run_json(*args: str, timeout: int = 30, role: str = "uia") -> dict:
    if role not in {"probe", "uia"} or type(timeout) is not int or not 1 <= timeout <= 120:
        raise ValueError("Bounded historical child role and timeout required")
    metadata = {"role": role, "timeout_seconds": timeout, "timed_out": False, "exit_code": None,
                "stdout_bytes": 0, "stderr_bytes": 0}

    def blocked(code):
        raise HistoricalChildFailure(code, dict(metadata)) from None

    # As for CMS inspection, regular files avoid waiting on descendant-held pipes.
    # The cap bounds accepted/read output, not temporary disk growth before timeout.
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run(args, cwd=ROOT, env=environment(), check=False, stdin=subprocess.DEVNULL,
                                    stdout=outgoing, stderr=errors, timeout=timeout)
            metadata["exit_code"] = result.returncode
        except subprocess.TimeoutExpired:
            metadata["timed_out"] = True
        except OSError as exc:
            kind = type(exc).__name__
            number = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
            metadata.update(exception_kind=kind if kind in PROBE_EXCEPTION_KINDS else "other",
                            os_error=number if type(number) is int and 0 <= number < 2 ** 32 else None)
            blocked("child.start_failed")
        metadata["stdout_bytes"] = os.fstat(outgoing.fileno()).st_size
        metadata["stderr_bytes"] = os.fstat(errors.fileno()).st_size
        outgoing.seek(0)
        raw = outgoing.read(256 * 1024 + 1)
        if role == "probe" and metadata["stderr_bytes"] <= 4096:
            errors.seek(0)
            # Never include raw stderr, arguments, paths or exception messages.
            for line in errors.read(4096).splitlines():
                if line.startswith(b"COSTFLOW_PROBE_PHASE:"):
                    phase = line.removeprefix(b"COSTFLOW_PROBE_PHASE:").decode("ascii", errors="ignore")
                    if phase in PROBE_PHASES:
                        metadata["probe_phase"] = phase
    if metadata["timed_out"]:
        blocked("child.timeout")
    if len(raw) > 256 * 1024 or metadata["stderr_bytes"] > 256 * 1024:
        blocked("child.output_limit")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        blocked("child.exit" if metadata["exit_code"] else "child.json_invalid")
    if metadata["exit_code"]:
        failure = value.get("failure") if isinstance(value, dict) else None
        if (role == "probe" and isinstance(value, dict) and set(value) == {"schema", "passed", "failure"}
                and value["schema"] == PROBE_SCHEMA and value["passed"] is False
                and isinstance(failure, dict) and set(failure) == {"phase", "exception_kind", "os_error"}
                and isinstance(failure["phase"], str) and failure["phase"] in PROBE_PHASES
                and isinstance(failure["exception_kind"], str) and failure["exception_kind"] in PROBE_EXCEPTION_KINDS
                and (failure["os_error"] is None or
                     type(failure["os_error"]) is int and 0 <= failure["os_error"] < 2 ** 32)):
            metadata.update(probe_phase=failure["phase"], exception_kind=failure["exception_kind"],
                            os_error=failure["os_error"])
            blocked("child.probe_failed")
        blocked("child.exit")
    if not isinstance(value, dict) or "error" in value:
        blocked("child.json_invalid")
    if role == "probe" and not valid_probe_receipt(value):
        blocked("child.json_invalid")
    return value


def valid_probe_receipt(value: dict) -> bool:
    fields = {"schema", "passed", "ownership_process", "pid", "dpapi_default_protector", "settings_preserved",
              "cache_canonical_hash", "sqlite_integrity"}
    if (set(value) != fields or value["schema"] != PROBE_SCHEMA or value["passed"] is not True
            or type(value["pid"]) is not int or value["pid"] <= 0
            or value["dpapi_default_protector"] is not True or value["settings_preserved"] is not True
            or value["sqlite_integrity"] != "ok" or not isinstance(value["cache_canonical_hash"], str)
            or re.fullmatch(r"[0-9a-f]{64}", value["cache_canonical_hash"]) is None):
        return False
    proof = value["ownership_process"]
    fields = {"controller_pid", "controller_created", "parent_pid", "parent_created", "child_pid", "child_created",
              "launcher_hops", "images_verified", "arguments_verified"}
    return (isinstance(proof, dict) and set(proof) == fields
            and all(type(proof[key]) is int and proof[key] > 0
                    for key in ("controller_pid", "parent_pid", "child_pid"))
            and all(type(proof[key]) in (int, float) and math.isfinite(proof[key]) and proof[key] > 0
                    for key in ("controller_created", "parent_created", "child_created"))
            and proof["controller_created"] <= proof["parent_created"] <= proof["child_created"]
            and type(proof["launcher_hops"]) is int and proof["launcher_hops"] in (0, 1)
            and proof["images_verified"] is True and proof["arguments_verified"] is True
            and proof["child_pid"] == value["pid"])


def probe(data: Path, seed: bool, checkpoint=lambda phase: None) -> dict:
    """One process uses real default DPAPI, never a test protector or credential."""
    checkpoint("imports")
    from costflow.db import SettingsDAO, open_db
    from costflow.services.business_api_read_cache import BusinessApiReadCache, ReadCacheKey

    settings_expected = acceptance.SETTINGS
    key = ReadCacheKey(account_id="synthetic-user", org_id="synthetic-org", read_model="synthetic-acceptance")
    envelope = {"revision": "synthetic-revision-1", "rows": [{"id": 1, "value": "preserve"}]}
    if seed:
        checkpoint("seed_settings")
        data.mkdir(exist_ok=False)
        db = open_db(str(data / "costflow.db"), device_settings_only=True)
        settings = SettingsDAO(db)
        for name, value in settings_expected.items():
            settings.set(name, value)
        db.close()
    checkpoint("cache_open")
    cache = BusinessApiReadCache(data / "state/business_api_read_cache.sqlite", ttl_seconds=3600)
    if seed:
        checkpoint("cache_protect")
        cache.put(key, envelope, revision="synthetic-revision-1")
    checkpoint("cache_unprotect")
    entry = cache.get(key)
    if entry is None or entry.envelope != envelope or entry.revision != "synthetic-revision-1":
        raise RuntimeError("Real DPAPI synthetic cold persistence failed")
    checkpoint("settings_readback")
    with sqlite3.connect(data / "costflow.db") as connection:
        if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("Synthetic settings database integrity failed")
        actual = {name: connection.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone()
                  for name in settings_expected}
    if actual != {name: (value,) for name, value in settings_expected.items()}:
        raise RuntimeError("Synthetic remembered-login settings changed")
    return {"pid": os.getpid(), "dpapi_default_protector": True, "settings_preserved": True,
            "cache_canonical_hash": entry.canonical_hash, "sqlite_integrity": "ok"}


def python_image(path: str) -> dict:
    image = Path(path).resolve(strict=True)
    if not image.is_file():
        raise RuntimeError("Exact Python image required")
    return {"path": str(image), "bytes": image.stat().st_size, "sha256": acceptance.digest(image)}


def python_process(pid: int) -> dict:
    import psutil

    process = psutil.Process(pid)
    if not process.is_running():
        raise RuntimeError("Live Python process required")
    return {"pid": pid, "parent_pid": process.ppid(), "created": process.create_time(),
            "image": python_image(process.exe())}


def python_ownership() -> dict:
    return {"controller": python_process(os.getpid()), "launcher": python_image(sys.executable),
            "base": python_image(sys._base_executable)}


def verify_python_parent(owner: dict, witness: dict) -> None:
    import psutil

    proof = owner["python_identity"]
    if not isinstance(proof, dict) or set(proof) != {"controller", "launcher", "base"}:
        raise RuntimeError("Exact Python ownership proof required")
    controller = python_process(owner["parent_pid"])
    child = python_process(os.getpid())
    if (controller != proof["controller"] or proof["launcher"] != python_image(sys.executable)
            or proof["base"] != python_image(sys._base_executable) or child["image"] != proof["base"]
            or controller["image"] != proof["base"] or controller["created"] > child["created"]):
        raise RuntimeError("Python process image or birth identity changed")
    if child["parent_pid"] != os.getppid():
        raise RuntimeError("Python parent readback changed")
    hops = 0
    parent = controller
    if child["parent_pid"] != owner["parent_pid"]:
        # CPython 3.13.7's Windows venv redirector passes GetCommandLineW unchanged.
        # Permit exactly this one image-bound process; never walk arbitrary ancestors.
        if sys.platform != "win32" or tuple(sys.version_info[:3]) != (3, 13, 7):
            raise RuntimeError("Only exact Windows locked venv redirector permitted")
        parent = python_process(child["parent_pid"])
        if (parent["parent_pid"] != controller["pid"] or parent["image"] != proof["launcher"]
                or proof["launcher"] == proof["base"]
                or not controller["created"] <= parent["created"] <= child["created"]):
            raise RuntimeError("Exact one-hop venv redirector ownership required")
        hops = 1
    expected = [str(Path(sys.executable).resolve()), *sys.argv]
    for pid in ({child["pid"], parent["pid"]} if hops else {child["pid"]}):
        command = psutil.Process(pid).cmdline()
        if (len(command) != len(expected) or len(command) < 2
                or str(Path(command[0]).resolve()) != expected[0]
                or Path(command[1]).resolve() != Path(expected[1]).resolve()
                or command[2:] != expected[2:]):
            raise RuntimeError("Exact probe command arguments required")
    # Re-read all live identities after command inspection to reject PID reuse/drift.
    if (python_process(controller["pid"]) != controller or python_process(parent["pid"]) != parent
            or python_process(child["pid"]) != child):
        raise RuntimeError("Python ownership identity changed during verification")
    witness.update(controller_pid=controller["pid"], controller_created=controller["created"],
                   parent_pid=parent["pid"], parent_created=parent["created"], child_pid=child["pid"],
                   child_created=child["created"], launcher_hops=hops, images_verified=True,
                   arguments_verified=True)


def profile_ownership(data: Path, ownership: Path, sha256: str, source: dict, seed: bool,
                      *, witness: dict | None = None) -> dict:
    if (data.is_symlink() or ownership.is_symlink() or not ownership.is_file()
            or ownership.stat().st_size > 4096 or acceptance.digest(ownership) != sha256):
        raise RuntimeError("Literal bounded parent-created profile ownership required")
    owner = json_file(ownership, 4096)
    fields = {"source", "parent_pid", "data", "challenge"}
    if (set(owner) not in (fields, fields | {"python_identity"})
            or type(owner["parent_pid"]) is not int or owner["parent_pid"] <= 0
            or owner["data"] != str(data) or owner["source"] != source
            or not isinstance(owner["challenge"], str)
            or re.fullmatch(r"[0-9a-f]{32}", owner["challenge"]) is None):
        raise RuntimeError("Parent-created diagnostic profile ownership required")
    if "python_identity" in owner:
        verify_python_parent(owner, witness if witness is not None else {})
    elif owner["parent_pid"] != os.getppid():
        # Legacy four-field owners remain strictly immediate-parent only.
        raise RuntimeError("Parent-created diagnostic profile ownership required")
    marker = data / ".historical-diagnostic-owner"
    if seed:
        if data.exists():
            raise RuntimeError("Pre-existing profile cannot be seeded")
    elif (marker.is_symlink() or not marker.is_file() or marker.stat().st_size != 32
          or marker.read_text() != owner["challenge"]):
        raise RuntimeError("Unrelated existing profile cannot be read")
    return owner


def execute_probe(args) -> dict:
    phase = "python"

    def checkpoint(value):
        nonlocal phase
        if value not in PROBE_PHASES:
            raise ValueError("Fixed native probe phase required")
        phase = value
        print("COSTFLOW_PROBE_PHASE:" + phase, file=sys.stderr, flush=True)

    try:
        checkpoint("python")
        cloud_dev.check_python()
        checkpoint("locks")
        cloud_dev.check_locks()
        checkpoint("host")
        if (os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_OS") != "Windows" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
                or args.data is None or args.data != Path(os.environ["APPDATA"]) / "CostFlow"
                or args.ownership is None):
            raise RuntimeError("Native fresh-profile probe only")
        source = {"commit": args.source_commit, "tree": args.source_tree}
        expected = [str(Path(__file__).resolve()), "--probe", args.probe, "--data", str(args.data),
                    "--source-commit", args.source_commit, "--source-tree", args.source_tree,
                    "--ownership", str(args.ownership), "--ownership-sha256", args.ownership_sha256]
        if sys.argv != expected:
            raise RuntimeError("Exact native probe arguments required")
        checkpoint("ownership_before")
        before = {}
        owner = profile_ownership(args.data, args.ownership, args.ownership_sha256, source,
                                  args.probe == "seed", witness=before)
        if "python_identity" not in owner:
            raise RuntimeError("Native probe requires image-bound controller ownership")
        checkpoint("source_before")
        cloud_dev.check_source(**source)
        result = probe(args.data, args.probe == "seed", checkpoint)
        checkpoint("marker")
        if args.probe == "seed":
            (args.data / ".historical-diagnostic-owner").write_text(owner["challenge"])
        checkpoint("source_after")
        cloud_dev.check_source(**source)
        checkpoint("ownership_after")
        after = {}
        profile_ownership(args.data, args.ownership, args.ownership_sha256, source, False, witness=after)
        if before != after:
            raise RuntimeError("Native probe ownership changed across database access")
        checkpoint("complete")
        return {"schema": PROBE_SCHEMA, "passed": True, "ownership_process": after, **result}
    except Exception as exc:
        kind = type(exc).__name__
        number = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        return {"schema": PROBE_SCHEMA, "passed": False,
                "failure": {"phase": phase, "exception_kind": kind if kind in PROBE_EXCEPTION_KINDS else "other",
                            "os_error": number if type(number) is int and 0 <= number < 2 ** 32 else None}}


def visible_windows() -> dict[int, int]:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    result = {}

    @callback_type
    def collect(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
                return False
            result[int(hwnd)] = pid.value
        return True

    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    if not user32.EnumWindows(collect, 0):
        raise RuntimeError("Visible desktop window inspection unavailable")
    return result


def window_kind(hwnd: int) -> str:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    title, classname = ctypes.create_unicode_buffer(512), ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, title, len(title))
    if not user32.GetClassNameW(hwnd, classname, len(classname)):
        raise RuntimeError("Window class inspection unavailable")
    # The pinned spec ships a Tk boot splash; never send it input or close it.
    if classname.value == "TkTopLevel":
        return "shipping-splash"
    if classname.value.startswith("Qt") and title.value == "CostFlow_X":
        return "login-candidate"
    raise RuntimeError("Unexpected owned window/dialog; no dismissal permitted")


def default_desktop() -> None:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    handle = user32.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS, no switch/input.
    if not handle:
        raise RuntimeError("Accessible Default desktop required; security gate may be present")
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        if (not user32.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed))
                or name.value != "Default"):
            raise RuntimeError("Non-Default or inaccessible desktop; no security action permitted")
    finally:
        user32.CloseDesktop(handle)


def visible_element(element: dict) -> bool:
    return (element.get("isOffscreen") is False and element.get("isEnabled") is True
            and all(type(element.get(k)) in {int, float} and math.isfinite(element[k])
                    and element[k] > 0 for k in ("width", "height")))


def tree_elements(tree: dict):
    windows = tree.get("windows") if isinstance(tree, dict) else None
    if not isinstance(windows, list) or len(windows) > 16:
        raise RuntimeError("Bounded UIA windows envelope required")
    count = 0

    def descend(elements, depth):
        nonlocal count
        if not isinstance(elements, list) or depth > 32:
            raise RuntimeError("Bounded nested UIA elements required")
        for element in elements:
            count += 1
            if count > 4096 or not isinstance(element, dict):
                raise RuntimeError("Bounded UIA element mapping required")
            yield element
            yield from descend(element.get("children", []), depth + 1)

    for window in windows:
        if (not isinstance(window, dict) or type(window.get("hwnd")) is not int
                or not 0 < window["hwnd"] < 2**64 or "dpiError" in window):
            raise RuntimeError("Exact inspected native HWND required")
        for element in descend(window.get("elements"), 0):
            yield window["hwnd"], element


def select_username(tree: dict, read_value) -> dict:
    matches = []
    for hwnd, element in tree_elements(tree):
        if (element.get("type") not in {"Edit", "TextBox"} or not visible_element(element)
                or element.get("isPassword") is True):
            continue
        selector = element.get("selector")
        if not isinstance(selector, str) or not 0 < len(selector) <= 256:
            raise RuntimeError("UIA selector invalid")
        if read_value(selector, hwnd).get("text") == acceptance.USERNAME:
            matches.append({"selector": selector, "hwnd": hwnd, "type": element["type"],
                            "width": element["width"], "height": element["height"]})
    if not matches:
        raise LookupError("Remembered username not visible yet")
    if len(matches) != 1:
        raise RuntimeError("Unique real visible remembered username control required")
    return matches[0]


def execute(context: dict, output: str, confirmation: str, *, provenance_only: bool = False) -> dict:
    if (type(provenance_only) is not bool or confirmation != CONFIRM or os.name != "nt"
            or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_OS") != "Windows" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
            or os.environ.get("QT_QPA_PLATFORM", "").casefold() in {"offscreen", "minimal"}):
        raise RuntimeError("One native hosted historical diagnostic boundary required")
    import psutil

    source = context["freeze"]["source"]
    cloud_dev.check_source(**source)
    data = Path(os.environ["APPDATA"]) / "CostFlow"
    if data.exists() or any((p.info["name"] or "").casefold() == "costflow.exe"
                            for p in psutil.process_iter(["name"])):
        raise RuntimeError("Fresh synthetic profile and no existing CostFlow required")
    root = cloud_dev.fresh_output(output)
    evidence = root / "evidence"
    evidence.mkdir()
    result = {"schema": SCHEMA, "source": source, "product_source": PRODUCT_SOURCE,
              "freeze_sha256": context["freeze_sha256"], "passed": False, "steps": {}, "failure": None,
              "current_candidate_qualified": False, "release_qualified": False,
              "exact_245_baseline_qualified": False, "upgrade_qualified": False,
              "business_qualified": False, "consumer_smartscreen_qualified": False,
              "trust_store_changed": False, "private_key_used": False, "run_attempt": 1,
              "diagnostic_mode": "public-provenance-only" if provenance_only else "historical-infrastructure",
              "provenance_checks": {}, "packaged_code_executed": False, "profile_accessed": False}
    tracked = {}
    proved_login_windows = {}
    server = None
    step = "public_provenance"
    files = context["files"]
    ownership = root / "profile-ownership.json"
    challenge = uuid.uuid4().hex

    def track(process):
        path = Path(process.exe()).resolve()
        if path != files["setup"] and root not in path.parents:
            raise RuntimeError("Process outside exact historical diagnostic paths")
        tracked[process.pid] = (process.create_time(), path)

    def refresh_children():
        # Discover the exact-image PyInstaller bootloader/UI child by lineage.
        for _ in range(8):
            added = False
            for process in psutil.process_iter(["pid", "ppid", "exe", "create_time"]):
                if process.pid in tracked or process.info["ppid"] not in tracked or not process.info["exe"]:
                    continue
                path = Path(process.info["exe"]).resolve()
                if path not in {exe.resolve(), (install / "Update.exe").resolve()}:
                    continue
                parent_created, _ = tracked[process.info["ppid"]]
                parent = psutil.Process(process.info["ppid"])
                if (parent.create_time() != parent_created
                        or Path(parent.exe()).resolve() != tracked[parent.pid][1]):
                    raise RuntimeError("Unseen child parent identity changed; no adoption permitted")
                if process.info["create_time"] < parent_created:
                    raise RuntimeError("Owned child creation precedes parent")
                role = "image" if path == exe.resolve() else "updater"
                signatures._bound_file(path, context["proof"]["files"][role]["bytes"],
                                       context["proof"]["files"][role]["sha256"])
                track(process)
                added = True
            if not added:
                return
        raise RuntimeError("Owned launch ancestry exceeds bound")

    def guard():
        default_desktop()
        if any((p.info["name"] or "").casefold() in SECURITY_PROCESSES
               for p in psutil.process_iter(["name"])):
            raise RuntimeError("Security process observed; no bypass or dismissal permitted")
        refresh_children()
        for hwnd, pid in visible_windows().items():
            if hwnd in baseline_windows:
                expected_pid, created = baseline_windows[hwnd]
                if pid != expected_pid or psutil.Process(pid).create_time() != created:
                    raise RuntimeError("Baseline desktop HWND owner changed")
            else:
                if pid not in tracked:
                    raise RuntimeError("Unexpected new desktop window; no action permitted")
                created, path = tracked[pid]
                process = psutil.Process(pid)
                if process.create_time() != created or Path(process.exe()).resolve() != path:
                    raise RuntimeError("Tracked desktop process identity changed")
                if path == files["setup"]:
                    raise RuntimeError("Unexpected visible silent-installer window; no dismissal permitted")
                kind = window_kind(hwnd)
                if (kind == "login-candidate" and pid in proved_login_windows
                        and hwnd != proved_login_windows[pid]):
                    raise RuntimeError("Unexpected extra owned login/dialog HWND")

    def wait_exit(process, timeout):
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            guard()
            if time.monotonic() >= deadline:
                raise RuntimeError("Historical process timeout; possible blocked security gate")
            time.sleep(0.2)
        guard()
        if process.returncode != 0:
            raise RuntimeError("Historical process failed")

    def close_owned(process, hwnd):
        from ctypes import wintypes

        guard()
        if (proved_login_windows.get(process.pid) != hwnd
                or visible_windows().get(hwnd) != process.pid):
            raise RuntimeError("Only exact proved login HWND may be closed")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        if not user32.PostMessageW(hwnd, 0x0010, 0, 0):
            raise RuntimeError("Exact owned-window close unavailable")
        deadline = time.monotonic() + 30
        while process.is_running():
            try:
                if process.status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            guard()
            if time.monotonic() >= deadline:
                raise RuntimeError("Owned application did not close")
            time.sleep(0.2)

    def cold_probe(seed=False):
        value = run_json(sys.executable, str(Path(__file__).resolve()), "--probe", "seed" if seed else "read",
                         "--data", str(data), "--source-commit", source["commit"], "--source-tree", source["tree"],
                         "--ownership", str(ownership), "--ownership-sha256", ownership_sha256, role="probe")
        if not value.get("dpapi_default_protector") or not value.get("settings_preserved"):
            raise RuntimeError("Native synthetic probe receipt invalid")
        return value

    def login_owner(timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            guard()
            matches = []
            for hwnd, pid in visible_windows().items():
                if pid not in tracked or tracked[pid][1] != exe.resolve() or window_kind(hwnd) != "login-candidate":
                    continue
                tree = run_json("winapp", "ui", "inspect", "-w", str(hwnd), "--depth", "12", "--json")
                try:
                    selected = select_username(tree, lambda selector, owner_hwnd: run_json(
                        "winapp", "ui", "get-value", selector, "-w", str(owner_hwnd), "--json"))
                except LookupError:
                    continue
                if selected["hwnd"] != hwnd:
                    raise RuntimeError("UIA HWND differs from inspected owned login window")
                matches.append((psutil.Process(pid), selected))
            if len(matches) > 1:
                raise RuntimeError("Multiple owned login windows")
            if len(matches) == 1:
                process, selected = matches[0]
                proved_login_windows[process.pid] = selected["hwnd"]
                return process, selected
            time.sleep(0.2)
        raise RuntimeError("Historical GUI window/selector unavailable")

    def wait_no_apps():
        deadline = time.monotonic() + 30
        while any(p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve()
                  for p in psutil.process_iter(["exe"])):
            guard()
            if time.monotonic() >= deadline:
                raise RuntimeError("Owned bootloader/UI launch tree did not fully exit")
            time.sleep(0.2)

    install = root / "install"
    exe = install / "current/CostFlow.exe"
    try:
        step = "probe_controller_identity"
        ownership.write_text(json.dumps({"source": source, "parent_pid": os.getpid(),
                                         "data": str(data), "challenge": challenge,
                                         "python_identity": python_ownership()}))
        ownership_sha256 = acceptance.digest(ownership)
        step = "public_provenance"
        proof = context["proof"]
        verify_public_provenance(context, root, result)
        if provenance_only:
            result["passed"] = True
            return result
        step = "dpapi_cold_persistence"
        result["profile_accessed"] = True
        result["steps"][step] = {"writer": None, "reader": None}
        writer = cold_probe(seed=True)
        result["steps"][step]["writer"] = writer
        reader = cold_probe()
        result["steps"][step]["reader"] = reader
        if writer["pid"] == reader["pid"] or writer["cache_canonical_hash"] != reader["cache_canonical_hash"]:
            raise RuntimeError("Distinct writer/reader DPAPI proof required")
        result["steps"][step] = {"writer": writer, "reader": reader}
        default_desktop()
        baseline_windows = {hwnd: (pid, psutil.Process(pid).create_time())
                            for hwnd, pid in visible_windows().items()}
        guard()
        row = {"PackageId": "CostFlow", "Version": "2.4.6", "Type": "Full",
               "FileName": files["full"].name, "Size": files["full"].stat().st_size,
               "SHA256": context["freeze"]["assets"]["full"]["sha256"].upper()}
        with files["full"].open("rb") as stream:
            row["SHA1"] = hashlib.file_digest(stream, "sha1").hexdigest().upper()  # noqa: S324
        payload = json.dumps({"Assets": [row]}, separators=(",", ":")).encode()

        class Feed(http.server.BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def do_GET(self):  # noqa: N802
                if self.path != "/velopack/releases.win.json":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Feed)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {**environment(), "COSTFLOW_MANIFEST_URL": f"http://127.0.0.1:{server.server_port}/manifest.json"}
        step = "ordinary_setup_install"
        signatures._bound_file(files["setup"], proof["files"]["setup"]["bytes"],
                               proof["files"]["setup"]["sha256"])
        setup = subprocess.Popen([str(files["setup"]), "--silent", "--installto", str(install),
                                  "--log", str(root / "setup.log")], cwd=root, env=env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        result["packaged_code_executed"] = True
        track(psutil.Process(setup.pid))
        wait_exit(setup, 180)
        signatures._bound_file(exe, proof["files"]["image"]["bytes"], proof["files"]["image"]["sha256"])
        signatures._bound_file(install / "Update.exe", proof["files"]["updater"]["bytes"],
                               proof["files"]["updater"]["sha256"])
        installed_version(install / "current/sq.version")
        auto = [p for p in psutil.process_iter(["name", "exe"])
                if p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve()]
        if auto:
            process, selected = login_owner()
            close_owned(process, selected["hwnd"])
            wait_no_apps()
        result["steps"][step] = {"installed_version": "2.4.6", "auto_launch_count": len(auto),
                                 "image_sha256": proof["files"]["image"]["sha256"]}
        step = "two_cold_native_launches"
        result["steps"][step] = []
        for _ in range(2):
            if any(p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve()
                   for p in psutil.process_iter(["exe"])):
                raise RuntimeError("All historical app processes must exit before cold launch")
            signatures._bound_file(exe, proof["files"]["image"]["bytes"], proof["files"]["image"]["sha256"])
            app = subprocess.Popen([str(exe)], cwd=exe.parent, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            launcher = psutil.Process(app.pid)
            track(launcher)
            process, selected = login_owner()
            guard()
            property_value = run_json("winapp", "ui", "get-property", selected["selector"],
                                      "-w", str(selected["hwnd"]), "--json")
            element = property_value.get("element", {})
            if not isinstance(element, dict) or not visible_element(element) or element.get("type") != selected["type"]:
                raise RuntimeError("Real visible UIA property witness invalid")
            witness = {"launcher_pid": app.pid, "pid": process.pid, "created": process.create_time(),
                       "image_sha256": proof["files"]["image"]["sha256"],
                       "username_control": selected, "profile": cold_probe()}
            close_owned(process, selected["hwnd"])
            wait_no_apps()
            signatures._bound_file(exe, proof["files"]["image"]["bytes"], proof["files"]["image"]["sha256"])
            result["steps"][step].append(witness)
        if result["steps"][step][0]["pid"] == result["steps"][step][1]["pid"]:
            raise RuntimeError("Distinct cold application PIDs required")
        result["passed"] = True
    except Exception as exc:
        result["failure"] = {"step": step, "type": type(exc).__name__}
        if isinstance(exc, (ProvenanceFailure, HistoricalChildFailure)):
            result["failure"].update(exc.receipt)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        # Failure cleanup touches only exact tracked task-owned process identities.
        for pid, (created, path) in tracked.items():
            try:
                process = psutil.Process(pid)
                if process.create_time() == created and Path(process.exe()).resolve() == path:
                    result["passed"] = False
                    result["forced_cleanup"] = True
                    if result["failure"] is None:
                        result["failure"] = {"step": "leftover_owned_process", "type": "RuntimeError"}
                    process.terminate()
                    process.wait(timeout=5)
                else:
                    result["passed"] = False
                    result["cleanup_complete"] = False
                    if result["failure"] is None:
                        result["failure"] = {"step": "cleanup_identity", "type": "RuntimeError"}
            except psutil.NoSuchProcess:
                pass
            except (psutil.Error, OSError):
                result["cleanup_complete"] = False
                result["passed"] = False
                if result["failure"] is None:
                    result["failure"] = {"step": "cleanup_access", "type": "RuntimeError"}
        try:
            cloud_dev.check_source(**source)
        except Exception:
            result["passed"] = False
            result["source_verified_after"] = False
            if result["failure"] is None:
                result["failure"] = {"step": "source_readback", "type": "RuntimeError"}
        encoded = (json.dumps(result, sort_keys=True) + "\n").encode()
        if len(encoded) > MAX_RECEIPT:
            raise RuntimeError("Historical diagnostic receipt exceeds 1MiB")
        (evidence / "receipt.json").write_bytes(encoded)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--freeze-sha256")
    parser.add_argument("--acquired", type=Path)
    parser.add_argument("--output")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--provenance-only", action="store_true")
    parser.add_argument("--repository-fixture", type=Path)
    parser.add_argument("--fixture-commit")
    parser.add_argument("--fixture-tree")
    parser.add_argument("--fixture-blob")
    parser.add_argument("--fixture-sha256")
    parser.add_argument("--acquisition-sha256")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--probe", choices=("seed", "read"))
    parser.add_argument("--data", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--ownership", type=Path)
    parser.add_argument("--ownership-sha256")
    args = parser.parse_args()
    if args.provenance_only and (not args.apply or args.probe or args.repository_fixture is not None):
        parser.error("Read-only provenance mode requires separate applied historical execution")
    if args.repository_fixture is not None:
        if args.apply or args.probe or args.freeze or args.acquired or not args.output:
            raise RuntimeError("Fixture preparation is separate from packaged execution")
        print(json.dumps(repository_fixture(args.repository_fixture, args.fixture_commit, args.fixture_tree,
                                           args.fixture_blob, args.fixture_sha256, args.freeze_sha256,
                                           args.acquisition_sha256,
                                           {"commit": args.source_commit, "tree": args.source_tree}, args.output)))
        return 0
    if args.probe:
        result = execute_probe(args)
        print(json.dumps(result))
        return 0 if result["passed"] else 1
    cloud_dev.check_python()
    cloud_dev.check_locks()
    if args.freeze is None or args.freeze_sha256 is None:
        parser.error("Exact historical freeze and SHA required")
    context = validate(args.freeze, args.freeze_sha256, args.acquired)
    cloud_dev.check_source(**context["freeze"]["source"])
    if not args.apply:
        print(json.dumps({"prepared": True, "executed": False, "schema": SCHEMA,
                          "current_candidate_qualified": False, "source": context["freeze"]["source"]}))
        return 0
    if not args.output:
        parser.error("Fresh diagnostic output required")
    result = execute(context, args.output, args.confirm, provenance_only=args.provenance_only)
    print(json.dumps({"passed": result["passed"], "diagnostic_mode": result["diagnostic_mode"],
                      "failure": result["failure"], "current_candidate_qualified": False}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError):
        raise SystemExit("Historical Windows diagnostic blocked; no release gate satisfied") from None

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
import shutil
import sqlite3
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import cloud_dev, cloud_release_assets  # noqa: E402
from scripts import cloud_windows_acceptance as acceptance  # noqa: E402
from scripts import cloud_windows_catalog as catalog  # noqa: E402
from scripts import cloud_windows_passive as passive  # noqa: E402
from scripts import cloud_windows_signature as signatures  # noqa: E402

SCHEMA = "costflow.historical_windows_diagnostic.v1"
PROOF_SCHEMA = "costflow.historical_public_signature_proof.v1"
NATIVE_INPUT_SCHEMA = "costflow.historical_native_signature_input.v1"
NATIVE_SIGNATURE_SELECTION = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security.Cryptography.Pkcs
$cms = [System.Security.Cryptography.Pkcs.SignedCms]::new()
$cms.Decode([System.IO.File]::ReadAllBytes($env:COSTFLOW_NATIVE_CMS_FILE))
if ($cms.SignerInfos.Count -ne 1) { throw 'single-primary-required' }
foreach ($attribute in $cms.SignerInfos[0].UnsignedAttributes) {
    # Ordinary timestamps are permitted but never separately qualified here.
    # Every other unsigned attribute, including nested/sealing signatures, blocks.
    if ($attribute.Oid.Value -notin @('1.2.840.113549.1.9.6', '1.3.6.1.4.1.311.3.3.1')) {
        throw 'secondary-signature-unsupported'
    }
}
@{single_primary_signature=$true; secondary_signatures_absent=$true} | ConvertTo-Json -Compress
"""
PRODUCT_SOURCE = "095e488d85ac9c5540d8383992054922af42d2c0"
ROOT_SHA256 = "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9"
ROOT_SHA1 = "87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4"
CONFIRM = "RUN ONE HISTORICAL COSTFLOW WINDOWS INFRASTRUCTURE DIAGNOSTIC"
MAX_RECEIPT = 1024 * 1024
FAILURE_PAIR_SCHEMA = "costflow.historical_guard_failure_pair.v1"
FAILURE_PAIR_WIRE_CAP = 192 * 1024
FAILURE_PAIR_SCOPES = {"native-passive", "observer-snapshots", "parent-observation"}
FIXTURE_PATH = "tests/fixtures/cloud_windows_historical_246/inputs.zip"
UPGRADE_FIXTURE_PATH = "tests/fixtures/cloud_windows_historical_244_246/inputs.zip"
NATIVE_UPGRADE_FIXTURE_PATH = "tests/fixtures/cloud_windows_native_upgrade_244_246/inputs.zip"
CANONICAL_SHA256 = "d27346f7dcaa1f47aca5088212176098134093df56bfe0be2e3c78fbca092711"
PROOF_SHA256 = "2104a5719387af3935d61529c7b1e8c0021ed25717d769daa7cf5e40edd144e0"
FIXTURE_MEMBERS = {"freeze.json", "acquisition.json", "public-proof.json", "canonical-public-evidence-246.json"}
CHECKS = {"pe_image_digest_verified", "cms_content_digest_verified", "signer_signature_verified",
          "timestamp_imprint_signature_verified"}
ROLE_IDS = {"setup": 598034903, "full": 598034912}
BASELINE_SOURCE = "fe1c1d3d5046abc653b5dee7af5b77a6c87ea2bc"
BASELINE_ROLE_IDS = {"setup": 597402415, "full": 597402411}
UPGRADE_SCHEMA = "costflow.historical_windows_inplace_upgrade.v1"
SETUP_PACKAGE_OFFSET = 4461568
PROVENANCE_CODES = {"full.bound_before", "full.bound_after", "package.images_directory", "package.open",
                    "package.manifest", "image.member", "image.extract", "updater.member", "updater.extract",
                    "setup.embedded_package"}
PROVENANCE_CODES.update(role + "." + stage for role in ("image", "updater", "setup")
                        for stage in ("bound_before", "cms_payload", "cms_verify", "cms_policy", "signature_selection",
                                      "native_trust", "native_policy",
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


def historical_identity(version: str) -> tuple[str, dict]:
    if version == "2.4.6":
        return PRODUCT_SOURCE, ROLE_IDS
    if version == "2.4.4":
        return BASELINE_SOURCE, BASELINE_ROLE_IDS
    raise RuntimeError("Only the fixed public 2.4.4 and 2.4.6 identities are supported")


def validate(freeze: Path, sha256: str, acquired: Path | None = None, *, version: str = "2.4.6",
             native_trust_required: bool = False) -> dict:
    product_source, role_ids = historical_identity(version)
    if (not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None
            or freeze.is_symlink() or not freeze.is_file() or freeze.stat().st_size > 64 * 1024
            or freeze.resolve() != freeze.absolute()):
        raise RuntimeError("Bounded literal freeze and exact SHA required")
    if acceptance.digest(freeze) != sha256:
        raise RuntimeError("Historical diagnostic freeze SHA mismatch")
    value = json_file(freeze, 64 * 1024)
    if (set(value) != {"schema", "ready", "source", "product_source", "assets"}
            or value.get("schema") != SCHEMA or value.get("ready") is not True
            or value.get("product_source") != product_source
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
        if role in role_ids:
            known = cloud_release_assets.known_asset(role_ids[role])
            if row != {"name": known["name"], "bytes": known["bytes"], "sha256": known["sha256"]}:
                raise RuntimeError("Historical artifact differs from immutable inventory")
        elif not isinstance(row, dict) or type(row.get("bytes")) is not int or row["bytes"] > 64 * 1024:
            raise RuntimeError("Small public proof required")
        files[role] = acceptance.bound_file(acquired if role in role_ids and acquired is not None
                                            else freeze.parent, row)
    proof = validate_proof(json_file(files["proof"], 64 * 1024), value["assets"], version=version,
                           native_trust_required=native_trust_required)
    return {"freeze": value, "freeze_sha256": sha256, "files": files, "proof": proof,
            "native_trust_required": native_trust_required}


def validate_proof(proof: dict, assets: dict, *, version: str = "2.4.6",
                   native_trust_required: bool = False) -> dict:
    product_source, _ = historical_identity(version)
    if type(native_trust_required) is not bool:
        raise RuntimeError("Explicit native trust policy required")
    keys = {"schema", "product_source", "root_der_base64"}
    if not native_trust_required:
        keys.add("files")
    if (set(proof) != keys
            or proof.get("schema") != (NATIVE_INPUT_SCHEMA if native_trust_required else PROOF_SCHEMA)
            or proof.get("product_source") != product_source):
        raise RuntimeError("Actual historical public inspection proof required")
    if not native_trust_required:
        if not isinstance(proof.get("files"), dict) or set(proof["files"]) != {"setup", "image", "updater"}:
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


def package_manifest(archive: zipfile.ZipFile, *, version: str = "2.4.6") -> dict:
    """Reject prerequisites before Setup can download or install any runtime."""
    historical_identity(version)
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
           {"id": "CostFlow", "version": version, "mainExe": "CostFlow.exe"}.items()):
        raise RuntimeError("Historical package identity mismatch")
    if fields.get("runtimeDependencies"):
        raise RuntimeError("Runtime prerequisite installation is outside diagnostic scope")
    return {"id": "CostFlow", "version": version, "mainExe": "CostFlow.exe",
            "runtime_dependencies": "none"}


def installed_version(path: Path, checks: dict | None = None, *, version: str = "2.4.6") -> str:
    historical_identity(version)
    checks = {} if checks is None else checks
    bounded = path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 65536
    require_infrastructure(checks, "install.version", bounded, file_available=bounded)
    actual = ET.parse(path).findtext(".//{*}version")
    require_infrastructure(checks, "install.version", actual == version, version_matches=actual == version)
    return actual


def repository_fixture(checkout: Path, commit: str, tree: str, blob: str, sha256: str,
                       freeze_sha256: str, acquisition_sha256: str, source: dict, output: str,
                       *, baseline_pins: dict | None = None, native_input_pins: dict | None = None) -> dict:
    """Bind fixed external-proof fixtures or the five-JSON native upgrade fixture."""
    native_members = {"baseline-freeze.json", "public-native-input.json", "baseline-public-native-input.json"}
    if native_input_pins is not None and (baseline_pins is not None or not isinstance(native_input_pins, dict)
            or set(native_input_pins) != native_members
            or any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
                   for value in native_input_pins.values())):
        raise RuntimeError("Three exact independent native upgrade input hashes required")
    native_required = native_input_pins is not None
    upgrade_pair = baseline_pins is not None or native_required
    extra_members = {"baseline-freeze.json", "baseline-public-proof.json", "canonical-public-evidence-244.json"}
    if baseline_pins is not None and (not isinstance(baseline_pins, dict) or set(baseline_pins) != extra_members
            or any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
                   for value in baseline_pins.values())):
        raise RuntimeError("Three exact independent public baseline input hashes required")
    fixture_path = NATIVE_UPGRADE_FIXTURE_PATH if native_required else UPGRADE_FIXTURE_PATH if upgrade_pair else FIXTURE_PATH
    members = ({"freeze.json", "acquisition.json"} | native_members if native_required
               else FIXTURE_MEMBERS | extra_members if upgrade_pair else FIXTURE_MEMBERS)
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
                 ("rev-parse", f"HEAD:{fixture_path}"): "fixture.blob",
                 ("status", "--porcelain", "--untracked-files=normal"): "fixture.clean"}[args]
        return cloud_dev.git_preflight(checkout, *args, phase=phase, env=environment()).strip()

    if (Path(git("rev-parse", "--show-toplevel")).resolve() != checkout
            or git("rev-parse", "HEAD") != commit or git("rev-parse", "HEAD^{tree}") != tree
            or git("status", "--porcelain", "--untracked-files=normal")
            or git("rev-parse", f"HEAD:{fixture_path}") != blob):
        raise RuntimeError("Fixture repository identity or clean state mismatch")
    bundle = checkout / fixture_path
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
        if (len(entries) != len(members) or {entry.filename for entry in entries} != members
                or any(entry.file_size > 64 * 1024 or entry.compress_type != zipfile.ZIP_STORED
                       or entry.flag_bits & 1 for entry in entries)):
            raise RuntimeError("Exact fixed bounded uncompressed public JSON inputs required")
        contents = {entry.filename: archive.read(entry) for entry in entries}
    expected = {"freeze.json": freeze_sha256, "acquisition.json": acquisition_sha256}
    expected.update(native_input_pins if native_required else
                    {"public-proof.json": PROOF_SHA256, "canonical-public-evidence-246.json": CANONICAL_SHA256})
    if baseline_pins is not None:
        expected.update(baseline_pins)
    if any(hashlib.sha256(contents[name]).hexdigest() != digest for name, digest in expected.items()):
        raise RuntimeError("Frozen public input hash mismatch")
    freeze = json.loads(contents["freeze.json"])
    acquisition = json.loads(contents["acquisition.json"])
    proof_name = "public-native-input.json" if native_required else "public-proof.json"
    proof = json.loads(contents[proof_name])
    if (not isinstance(freeze, dict) or set(freeze) != {"schema", "ready", "source", "product_source", "assets"}
            or freeze.get("schema") != SCHEMA or freeze.get("ready") is not True
            or freeze.get("product_source") != PRODUCT_SOURCE or freeze.get("source") != source
            or acquisition.get("source") != source or acquisition.get("ready") is not True):
        raise RuntimeError("Public inputs must bind exact frozen execution source")
    plan = cloud_release_assets.plan_assets(acquisition)
    known = [cloud_release_assets.known_asset(asset_id) for asset_id in ROLE_IDS.values()]
    assets = {role: {key: row[key] for key in ("name", "bytes", "sha256")}
              for role, row in zip(ROLE_IDS, known, strict=True)}
    assets["proof"] = {"name": proof_name, "bytes": len(contents[proof_name]), "sha256": expected[proof_name]}
    baseline_known = [] if not upgrade_pair else [cloud_release_assets.known_asset(asset_id)
                                                for asset_id in BASELINE_ROLE_IDS.values()]
    if plan["assets"] != baseline_known + known or freeze.get("assets") != assets:
        raise RuntimeError("Only the exact two historical assets and public proof are permitted")
    validate_proof(proof, assets, native_trust_required=native_required)
    if upgrade_pair:
        baseline = json.loads(contents["baseline-freeze.json"])
        baseline_assets = {role: {key: row[key] for key in ("name", "bytes", "sha256")}
                           for role, row in zip(BASELINE_ROLE_IDS, baseline_known, strict=True)}
        baseline_proof_name = "baseline-public-native-input.json" if native_required else "baseline-public-proof.json"
        baseline_assets["proof"] = {"name": baseline_proof_name,
                                   "bytes": len(contents[baseline_proof_name]),
                                   "sha256": expected[baseline_proof_name]}
        if baseline != {"schema": SCHEMA, "ready": True, "source": source,
                        "product_source": BASELINE_SOURCE, "assets": baseline_assets}:
            raise RuntimeError("Baseline public inputs must bind exact fixed 2.4.4 identity and harness")
        validate_proof(json.loads(contents[baseline_proof_name]), baseline_assets, version="2.4.4",
                       native_trust_required=native_required)
    if acceptance.digest(bundle) != sha256 or git("status", "--porcelain", "--untracked-files=normal"):
        raise RuntimeError("Fixture changed during input validation")
    target = Path(output).absolute()
    if target == checkout or checkout in target.parents or target.resolve() != target:
        raise RuntimeError("Extracted inputs must remain outside the fixture checkout")
    print('{"historical_fixture":"extract"}', file=sys.stderr, flush=True)
    destination = cloud_dev.fresh_output(output)
    for name, content in contents.items():
        (destination / name).write_bytes(content)
    if native_required:
        # This public DER is derived from the hash-bound JSON, never another input
        # source or an assertion of system trust. Root mutation has separate gates.
        (destination / "costflow_ca.cer").write_bytes(base64.b64decode(proof["root_der_base64"], validate=True))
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


def native_signature_selection(payload: bytes) -> dict:
    """Use Microsoft's attribute reader; do not implement another crypto verifier."""
    if not isinstance(payload, bytes) or not 0 < len(payload) <= signatures.MAX_CERTIFICATE_BYTES:
        raise RuntimeError("Bounded actual CMS required")
    child_env = environment()
    executable = shutil.which("pwsh", path=child_env.get("PATH", child_env.get("Path")))
    process = {"executable": "pwsh", "available": executable is not None,
               "timeout_seconds": signatures.CMS_TIMEOUT_SECONDS, "timed_out": False,
               "exit_code": None, "elapsed_ms": 0, "stdout_bytes": 0, "stderr_bytes": 0}
    started = time.monotonic()

    def blocked(code):
        process["elapsed_ms"] = min(2147483647, max(0, round((time.monotonic() - started) * 1000)))
        raise signatures.SignatureDiagnosticError(code, dict(process)) from None

    if executable is None:
        blocked("cms.executable_missing")
    directory = tempfile.TemporaryDirectory(prefix="costflow-native-cms-")
    primary = None
    try:
        path = Path(directory.name) / "signature.der"
        path.write_bytes(payload)
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            def measure():
                for key, stream in (("stdout_bytes", output), ("stderr_bytes", errors)):
                    try:
                        process[key] = os.fstat(stream.fileno()).st_size
                    except OSError:
                        process.pop(key, None)  # Unmeasured output cannot replace the first child failure.

            try:
                result = subprocess.run([executable, "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-Command", NATIVE_SIGNATURE_SELECTION], stdin=subprocess.DEVNULL,
                    stdout=output, stderr=errors, timeout=signatures.CMS_TIMEOUT_SECONDS, check=False,
                    env={**child_env, "COSTFLOW_NATIVE_CMS_FILE": str(path)})
            except subprocess.TimeoutExpired:
                process["timed_out"] = True
                measure()
                blocked("cms.timeout")
            except OSError:
                blocked("cms.start_failed")
            process["exit_code"] = result.returncode
            measure()
            if result.returncode:
                blocked("cms.child_exit")
            output.seek(0)
            raw = output.read(4097)
        if len(raw) > 4096:
            blocked("cms.output_limit")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            blocked("cms.json_invalid")
        if (not isinstance(value, dict) or set(value) != {"single_primary_signature", "secondary_signatures_absent"}
                or any(value[key] is not True for key in value)):
            blocked("cms.receipt_invalid")
        return value
    except Exception as exc:
        primary = exc
        raise
    finally:
        try:
            directory.cleanup()
        except OSError:
            if primary is None:
                raise RuntimeError("Owned signature selection input cleanup failed") from None


def assess(path: Path, identity: dict, proof: dict, *, checks: dict | None = None, role: str = "image",
           native_trust_required: bool = False) -> dict:
    if role not in {"image", "updater", "setup"} or type(native_trust_required) is not bool:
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
    if native_trust_required:
        selection = provenance_check(checks, role + ".signature_selection", lambda: native_signature_selection(payload))
        checks[role + ".signature_selection"]["result"] = selection
    native = provenance_check(checks, role + ".native_trust", lambda: signatures._native_trust(path))
    checks[role + ".native_trust"]["result"] = native
    if native_trust_required:
        def native_policy():
            if (not isinstance(native, dict) or native.get("trusted") is not True
                    or native.get("status") != "0x00000000" or native.get("state_closed") is not True
                    or native.get("policy") != "cache-only-no-revocation"):
                raise RuntimeError("Native Authenticode provider must succeed without trust-store changes")

        provenance_check(checks, role + ".native_policy", native_policy)
    provenance_check(checks, role + ".bound_after",
                     lambda: signatures._bound_file(path, identity["bytes"], identity["sha256"]))
    return {"sha256": identity["sha256"], "bytes": identity["bytes"], "public_chain": chain,
            "cms_signature_rechecked": True,
            "pe_image_binding": "windows-authenticode-policy" if native_trust_required else "external-byte-bound-proof",
            "timestamp_imprint_signature": "not-separately-qualified" if native_trust_required else "external-byte-bound-proof",
            "native_os_trust": native, "release_gate_satisfied": False}


def verify_public_provenance(context: dict, root: Path, result: dict) -> None:
    """Read and verify all three public PEs; never execute packaged code or touch profiles."""
    files, proof = context["files"], context["proof"]
    native_required = context.get("native_trust_required", False)
    if type(native_required) is not bool:
        raise RuntimeError("Explicit historical signature policy required")
    if native_required:
        # Input contains only the public anchor. Member identities come from the
        # original full package's pinned hash, never from asserted crypto flags.
        validate_proof(proof, context["freeze"]["assets"],
                       version="2.4.4" if context["freeze"].get("product_source") == BASELINE_SOURCE else "2.4.6",
                       native_trust_required=True)
        proof = {**proof, "files": {"setup": {key: context["freeze"]["assets"]["setup"][key]
                                              for key in ("bytes", "sha256")}}}
    checks = result["provenance_checks"]
    images = root / "public-images"
    provenance_check(checks, "package.images_directory", lambda: images.mkdir())
    full = context["freeze"]["assets"]["full"]

    def bound_full():
        return signatures._bound_file(files["full"], full["bytes"], full["sha256"])

    provenance_check(checks, "full.bound_before", bound_full)
    with provenance_check(checks, "package.open", lambda: zipfile.ZipFile(files["full"])) as archive:
        result["steps"]["public_provenance"] = {
            "package_manifest": provenance_check(checks, "package.manifest", lambda: package_manifest(archive,
                **({"version": "2.4.4"} if context["freeze"].get("product_source") == BASELINE_SOURCE else {})))}
        for role, member in {"image": "lib/app/CostFlow.exe", "updater": "lib/app/Squirrel.exe"}.items():
            def select_member(member=member, role=role):
                entries = [x for x in archive.infolist() if x.filename == member]
                if (len(entries) != 1 or entries[0].is_dir() or entries[0].flag_bits & 1
                        or not 0 < entries[0].file_size <= signatures.MAX_FILE_BYTES
                        or not native_required and entries[0].file_size != proof["files"][role]["bytes"]):
                    raise RuntimeError("Exact historical package PE proof mismatch")
                return entries[0]

            entry = provenance_check(checks, role + ".member", select_member)
            target = images / (role + ".exe")

            def extract(entry=entry, target=target):
                remaining, digest = entry.file_size, hashlib.sha256()
                with archive.open(entry) as incoming, target.open("xb") as outgoing:
                    while chunk := incoming.read(1024 * 1024):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise RuntimeError("Historical PE member exceeds its bounded size")
                        digest.update(chunk)
                        outgoing.write(chunk)
                if remaining:
                    raise RuntimeError("Historical PE member incomplete")
                return {"bytes": entry.file_size, "sha256": digest.hexdigest()}

            measured = provenance_check(checks, role + ".extract", extract)
            if native_required:
                proof["files"][role] = measured
            result["steps"]["public_provenance"][role] = assess(
                target, proof["files"][role], proof, checks=checks, role=role,
                **({"native_trust_required": True} if native_required else {}))
    provenance_check(checks, "full.bound_after", bound_full)
    result["steps"]["public_provenance"]["setup"] = assess(
        files["setup"], proof["files"]["setup"], proof, checks=checks, role="setup",
        **({"native_trust_required": True} if native_required else {}))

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
    if native_required:
        context["proof"] = proof
        result["steps"]["public_provenance"].update(
            signature_policy="native-success-required", member_identity_origin="sha256-bound-original-full-package",
            timestamp_separately_qualified=False, revocation_qualified=False, consumer_smartscreen_qualified=False)


def environment() -> dict:
    allowed = {"path", "systemroot", "windir", "pathext", "temp", "tmp", "userprofile",
               "appdata", "localappdata", "comspec", "programfiles", "programfiles(x86)",
               "programw6432", "github_actions", "runner_os", "github_run_attempt"}
    # Nonsecret immutable action scope/host fields for the separate paging worker.
    allowed |= {"github_sha", "github_run_id", "runner_environment", "runner_temp"}
    result = {k: v for k, v in os.environ.items() if k.casefold() in allowed}
    result.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", WINAPP_CLI_UPDATE_CHECK="0")
    return result


PROBE_SCHEMA = "costflow.historical_native_probe.v1"
ROOT_CAPABILITY_SCHEMA = "costflow.owned_qt_uia_root.v1"
ROOT_CAPABILITY_FACTS = {"readable", "root_owner", "pid_matches", "hwnd_matches", "window_type", "window_pattern",
                         "nonmodal", "non_dialog", "visible"}
PROBE_PHASES = {"python", "locks", "host", "ownership_before", "source_before", "imports", "seed_settings",
                "cache_open", "cache_protect", "cache_unprotect", "settings_readback", "marker",
                "source_after", "ownership_after", "complete"}
PROBE_EXCEPTION_KINDS = {"RuntimeError", "OSError", "ValueError", "ImportError", "ModuleNotFoundError",
                         "PermissionError", "FileNotFoundError", "ReadCacheProtectionError", "LookupError", "NoSuchProcess", "AccessDenied", "ZombieProcess", "TimeoutExpired", "TimeoutError", "other"}
CHILD_CODES = {"child.start_failed", "child.timeout", "child.output_limit", "child.exit", "child.json_invalid",
               "child.probe_failed", "child.uia_failed", "child.observation_failed"}
OBSERVER_PRIMITIVES = {
    "path.literal", "path.absolute", "path.drive", "path.api", "path.volume", "path.attributes",
    "path.readable", "path.reparse", "path.symlink",
    "command.base", "command.site", "command.venv", "command.site_directory", "command.overrides",
    "command.base_image", "command.controller_image", "command.image_binding",
    "overrides.api", "overrides.dll", "overrides.dll_path", "overrides.config", "overrides.enumerate",
    "process.inspect", "process.birth_read", "process.path_read", "process.birth", "process.path_length",
    "process.session", "process.identity_readback", "process.identity_changed", "process.budget",
    "image.open", "image.stat_before", "image.path_stat_before", "image.size", "image.stable_before",
    "image.read", "image.stat_after", "image.path_stat_after", "image.stable_after", "image.stamp_runtime",
    "worker.start", "worker.ready_poll", "worker.ready_read", "worker.ready_nonce", "worker.ready_budget",
    "worker.ack", "worker.argv_path", "worker.identity_initial", "worker.dependencies", "worker.ready_shape",
    "output.measure", "barrier.create", "barrier.cleanup",
    "process.dependencies", "worker.poll", "worker.early_exit", "worker.inspect", "worker.argv_read",
    "worker.image_path", "worker.expected_image", "worker.image_hash", "worker.parent_read",
    "worker.parent", "worker.argv_length", "worker.argv_executable", "worker.argv_arguments",
    "worker.identity_reread", "worker.identity_match", "worker.controller", "worker.wait",
    "worker.cleanup_poll", "worker.kill", "worker.reap", "worker.unclassified",
}

OBSERVER_PRIMITIVES.update({
    'snapshot.validate.coverage.01',
    'snapshot.validate.coverage.02',
    'snapshot.validate.envelope.01',
    'snapshot.validate.envelope.02',
    'snapshot.validate.envelope.03',
    'snapshot.validate.envelope.04',
    'snapshot.validate.envelope.05',
    'snapshot.validate.envelope.06',
    'snapshot.validate.process.01',
    'snapshot.validate.process.02',
    'snapshot.validate.process.03',
    'snapshot.validate.process.04',
    'snapshot.validate.process.05',
    'snapshot.validate.process.06',
    'snapshot.validate.process.07',
    'snapshot.validate.process.08',
    'snapshot.validate.process.09',
    'snapshot.validate.process.10',
    'snapshot.validate.process.11',
    'snapshot.validate.process.12',
    'snapshot.validate.security.01',
    'snapshot.validate.security.02',
    'snapshot.validate.security.03',
    'snapshot.validate.security_identity.01',
    'snapshot.validate.security_identity.02',
    'snapshot.validate.security_identity.03',
    'snapshot.validate.snapshot.01',
    'snapshot.validate.snapshot.02',
    'snapshot.validate.snapshot.03',
    'snapshot.validate.snapshot.04',
    'snapshot.validate.snapshot.05',
    'snapshot.validate.snapshot.06',
    'snapshot.validate.snapshot.07',
    'snapshot.validate.snapshot.08',
    'snapshot.validate.snapshot.09',
    'snapshot.validate.snapshot.10',
    'snapshot.validate.snapshot.11',
    'snapshot.validate.snapshot.12',
    'snapshot.validate.window.01',
    'snapshot.validate.window.02',
    'snapshot.validate.window.03',
    'snapshot.validate.window.04',
    'snapshot.validate.window.05',
    'snapshot.validate.window.06',
    'snapshot.validate.window.07',
    'snapshot.validate.window.08',
    'snapshot.validate.window.09',
    'snapshot.validate.window.10',
    'snapshot.validate.window.11',
    'snapshot.validate.window.12',
    'snapshot.validate.window.13',
})
OBSERVER_PRIMITIVES.update(passive.PREDICATES)
OBSERVER_PRIMITIVES.update({
    'snapshot.names.birth_finite',
    'snapshot.names.birth_positive',
    'snapshot.names.birth_read',
    'snapshot.names.birth_readback_finite',
    'snapshot.names.birth_readback_positive',
    'snapshot.names.birth_readback_read',
    'snapshot.names.birth_readback_sentinel',
    'snapshot.names.birth_readback_type',
    'snapshot.names.birth_sentinel',
    'snapshot.names.birth_type',
    'snapshot.names.name_changed',
    'snapshot.names.name_readback',
    'snapshot.names.name_readback_type',
    'snapshot.names.placeholder_name',
    'snapshot.names.placeholder_name_readback',
    'snapshot.names.placeholder_runtime',
})
OBSERVER_PRIMITIVES.update({
    'snapshot.api',
    'snapshot.context.thread_id',
    'snapshot.context.station_handle',
    'snapshot.context.station_name',
    'snapshot.context.station_kind',
    'snapshot.context.thread_handle',
    'snapshot.context.thread_name',
    'snapshot.context.thread_kind',
    'snapshot.context.api',
    'snapshot.context.name',
    'snapshot.context.query',
    'snapshot.context.session',
    'snapshot.context.station',
    'snapshot.context.thread',
    'snapshot.desktop.close',
    'snapshot.desktop.name',
    'snapshot.desktop.open',
    'snapshot.guard.untracked',
    'snapshot.json.envelope',
    'snapshot.json.failure',
    'snapshot.json.parse',
    'snapshot.names.birth',
    'snapshot.names.birth_readback',
    'snapshot.names.duplicate',
    'snapshot.names.enumerate',
    'snapshot.names.enumeration_stable',
    'snapshot.names.identity_changed',
    'snapshot.names.pid',
    'snapshot.names.process',
    'snapshot.names.read',
    'snapshot.names.shape',
    'snapshot.names.type',
    'snapshot.runtime.locks',
    'snapshot.runtime.python',
    'snapshot.session.api',
    'snapshot.session.buffer',
    'snapshot.session.free',
    'snapshot.session.query',
    'snapshot.session.size',
    'snapshot.session.state',
    'snapshot.source.after',
    'snapshot.source.before',
    'snapshot.unclassified',
    'snapshot.window.alive',
    'snapshot.window.class',
    'snapshot.window.count',
    'snapshot.window.duplicate',
    'snapshot.window.enumerate',
    'snapshot.window.identity_changed',
    'snapshot.window.identity_readback',
    'snapshot.window.owner',
    'snapshot.window.pid',
    'snapshot.window.thread',
})

OBSERVER_PRIMITIVES.update(
    f"{stage}.{field}"
    for stage in ("image.stable_before", "image.handle_stable", "image.stable_after")
    for field in ("dev", "ino", "size", "mtime", "ctime", "birthtime")
)


class ObserverPrimitiveFailure(RuntimeError):
    """Only fixed primitive identifiers cross the diagnostic boundary."""
    def __init__(self, code: str, exc: Exception | None = None):
        message = exc if isinstance(exc, str) else None
        if message is not None:
            exc = None
        if not isinstance(code, str) or code not in OBSERVER_PRIMITIVES:
            raise ValueError("Fixed observer primitive required")
        self.code = code
        self.kind = type(exc).__name__ if exc is not None else "RuntimeError"
        self.os_error = (getattr(exc, "winerror", None) or getattr(exc, "errno", None)) if exc else None
        self.receipt = {"observer_primitive": code,
                        "exception_kind": self.kind if self.kind in PROBE_EXCEPTION_KINDS else "other",
                        "os_error": self.os_error if type(self.os_error) is int and 0 <= self.os_error < 2 ** 32 else None}
        super().__init__(message or code)


def observer_call(code: str, action):
    try:
        return action()
    except ObserverPrimitiveFailure:
        raise
    except Exception as exc:
        raise ObserverPrimitiveFailure(code, exc) from None


def observer_require(code: str, condition: bool) -> None:
    if not condition:
        raise ObserverPrimitiveFailure(code)


def measure_observer_output(metadata, outgoing, errors):
    if metadata.get("output_measured") or "output_measurement_primitive" in metadata:
        return
    try:
        sizes = observer_call("output.measure", lambda: (
            os.fstat(outgoing.fileno()).st_size, os.fstat(errors.fileno()).st_size))
        metadata.update(stdout_bytes=sizes[0], stderr_bytes=sizes[1], output_measured=True)
    except ObserverPrimitiveFailure:
        metadata.update(stdout_bytes=None, stderr_bytes=None, output_measured=False,
                        output_measurement_primitive="output.measure")

UIA_ERROR_CODES = {"missing_app", "missing_selector", "element_not_found", "stale_element", "invalid_arguments",
                   "internal_error", "zero_size_element", "foreground_not_target", "focus_not_acquired",
                   "no_interactive_desktop", "target_moved", "no_target", "injection_unsupported",
                   "ambiguous_selector", "output_exists", "frame_output_failed", "partial_output",
                   "cancelled", "desktop_coordination_unavailable", "invalid_ui_workflow_id", "queue_capacity_exceeded"}
UIA_OPERATIONS = {"ui.inspect", "ui.get_value", "ui.get_property"}
TARGET_ROOT_FACTS = {"root_read_succeeded", "root_owner_matches", "root_parent_zero", "root_is_window",
                     "root_nonmodal", "root_pid_matches", "root_hwnd_matches"}
TARGET_IDENTITY_FACTS = TARGET_ROOT_FACTS - {"root_nonmodal"}
NONMODAL_PREDICATES = {"uia_error_absent", "is_dialog_false", "property_errors_empty",
                      "window_pattern_boolean", "is_modal_false"}
TARGET_PROPERTY_STATES = {"true", "false", "integer", "unsupported", "failed", "unmeasured", "invalid"}


def valid_target_root_facts(value):
    return type(value) is dict and set(value) == TARGET_ROOT_FACTS and all(type(v) is bool for v in value.values())


def target_nonmodal_diagnostics(uia):
    """Describe already-read properties; no names, native IDs or extra UIA reads."""
    raw_errors = uia.get("property_errors", {})
    errors = raw_errors if type(raw_errors) is dict else {}
    predicates = {"uia_error_absent": "error" not in uia,
                  "is_dialog_false": uia.get("is_dialog") is False,
                  "property_errors_empty": type(raw_errors) is dict and not raw_errors,
                  "window_pattern_boolean": type(uia.get("window_pattern")) is bool,
                  "is_modal_false": uia.get("is_modal") is False}
    properties, failure_states = {}, {}
    for key, (_, kind) in passive.PROPERTIES.items():
        value = uia.get(key)
        if key in errors:
            error = errors[key] if type(errors[key]) is dict else {}
            unsupported = passive.canonical_unknown(uia, key) if type(errors[key]) is dict else False
            properties[key] = "unsupported" if unsupported else "failed"
            predicate, hresult = error.get("predicate"), error.get("hresult")
            failure_states[key] = {
                "predicate": predicate if type(predicate) is str and predicate in passive.PREDICATES else "unknown",
                "hresult": hresult if type(hresult) is str and re.fullmatch(r"0x[0-9a-f]{8}", hresult) else None,
                "cleanup_reported": bool(error.get("cleanup")), "canonical_unsupported": unsupported}
        elif type(value) is kind:
            properties[key] = ("true" if value else "false") if kind is bool else "integer"
        else:
            properties[key] = "unmeasured" if value is None else "invalid"
    return {"schema": "costflow.target_nonmodal_diagnostics.v1", "required_for_owned_target": False,
            "root_nonmodal": all(predicates.values()), "predicates": predicates,
            "properties": properties, "property_errors": failure_states,
            "unknown_property_error": type(raw_errors) is not dict or bool(set(errors) - set(passive.PROPERTIES))}


def valid_target_nonmodal_diagnostics(value):
    if (type(value) is not dict or set(value) != {"schema", "required_for_owned_target", "root_nonmodal",
            "predicates", "properties", "property_errors", "unknown_property_error"}
            or value["schema"] != "costflow.target_nonmodal_diagnostics.v1"
            or value["required_for_owned_target"] is not False
            or type(value["root_nonmodal"]) is not bool or type(value["unknown_property_error"]) is not bool
            or type(value["predicates"]) is not dict or set(value["predicates"]) != NONMODAL_PREDICATES
            or any(type(v) is not bool for v in value["predicates"].values())
            or value["root_nonmodal"] != all(value["predicates"].values())
            or type(value["properties"]) is not dict or set(value["properties"]) != set(passive.PROPERTIES)
            or any(type(v) is not str or v not in TARGET_PROPERTY_STATES for v in value["properties"].values())
            or type(value["property_errors"]) is not dict or set(value["property_errors"]) - set(passive.PROPERTIES)):
        return False
    for error in value["property_errors"].values():
        if (type(error) is not dict or set(error) != {"predicate", "hresult", "cleanup_reported", "canonical_unsupported"}
                or type(error["predicate"]) is not str
                or error["predicate"] != "unknown" and error["predicate"] not in passive.PREDICATES
                or error["hresult"] is not None and (type(error["hresult"]) is not str
                    or re.fullmatch(r"0x[0-9a-f]{8}", error["hresult"]) is None)
                or any(type(error[k]) is not bool for k in ("cleanup_reported", "canonical_unsupported"))):
            return False
    return True


class HistoricalChildFailure(RuntimeError):
    def __init__(self, code: str, receipt: dict, *, failure_observation=None):
        if code not in CHILD_CODES:
            raise ValueError("Fixed child diagnostic code required")
        clean = {}
        for key, value in receipt.items():
            if ((key == "role" and value in ("probe", "uia", "observation", "root"))
                    or (key == "available" and type(value) is bool)
                    or (key == "operation" and isinstance(value, str) and value in UIA_OPERATIONS)
                    or (key == "uia_error_code" and isinstance(value, str) and value in UIA_ERROR_CODES)
                    or (key == "timed_out" and type(value) is bool)
                    or (key == "timeout_seconds" and type(value) is int and 1 <= value <= 120)
                    or (key == "exit_code" and (value is None or type(value) is int and -(2 ** 31) <= value < 2 ** 32))
                    or (key in {"stdout_bytes", "stderr_bytes"} and (value is None or type(value) is int and 0 <= value < 2 ** 63))
                    or (key == "probe_phase" and isinstance(value, str) and value in PROBE_PHASES)
                    or (key == "exception_kind" and isinstance(value, str) and value in PROBE_EXCEPTION_KINDS)
                    or (key == "os_error" and (value is None or type(value) is int and 0 <= value < 2 ** 32))):
                clean[key] = value
            if ((key in {"direct_worker", "worker_reaped", "worker_terminated"} and type(value) is bool)
                    or (key in {"worker_pid", "controller_pid"} and type(value) is int and 0 < value < 2 ** 32)
                    or (key in {"worker_created", "controller_created"} and type(value) in (int, float)
                        and math.isfinite(value) and value > 0)
                    or (key == "worker_image_path" and isinstance(value, str) and 0 < len(value) <= 1024)
                    or (key == "observer_stage" and isinstance(value, str) and value in OBSERVER_STAGES)
                    or (key == "infrastructure_code" and isinstance(value, str) and value in INFRA_CODES)
                    or (key == "worker_image_sha256" and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value))):
                clean[key] = value
            if ((key in {"observer_primitive", "observer_cleanup_primitive", "output_measurement_primitive",
                         "barrier_cleanup_primitive"} and isinstance(value, str) and value in OBSERVER_PRIMITIVES)
                    or (key in {"output_measured", "worker_ready", "image_same", "hash_same", "parent_same", "argv0_path_same",
                                "argv_tail_same", "birth_stable", "argv_executable_path_equal",
                                "argv_executable_literal_equal", "argv_arguments_equal"} and type(value) is bool)):
                clean[key] = value
        if "name_scan" in receipt and valid_name_scan(receipt["name_scan"]):
            clean["name_scan"] = dict(receipt["name_scan"])
        if "check_states" in receipt and valid_check_states(receipt["check_states"]):
            clean["check_states"] = receipt["check_states"]
        if "target_root_facts" in receipt and valid_target_root_facts(receipt["target_root_facts"]):
            clean["target_root_facts"] = dict(receipt["target_root_facts"])
        if "target_nonmodal_diagnostics" in receipt and valid_target_nonmodal_diagnostics(receipt["target_nonmodal_diagnostics"]):
            clean["target_nonmodal_diagnostics"] = receipt["target_nonmodal_diagnostics"]
        self.receipt = {"diagnostic_code": code, "child_process": clean}
        self.failure_observation = failure_observation
        super().__init__(code)


def valid_root_binding(value) -> bool:
    if type(value) is not dict or set(value) != {"source", "target"}:
        return False
    source, target = value["source"], value["target"]
    return (type(source) is dict and set(source) == {"commit", "tree"}
            and all(type(v) is str and re.fullmatch(r"[0-9a-f]{40}", v) is not None for v in source.values())
            and type(target) is dict and set(target) == {"pid", "hwnd", "creation"}
            and all(type(target[k]) is int and 0 < target[k] < 2 ** (32 if k == "pid" else 64) for k in target))


def valid_root_receipt(value, binding) -> bool:
    """Private request binding; nine measured booleans are still required by the action guard."""
    return (valid_root_binding(binding) and type(value) is dict
            and set(value) == {"schema", "source", "target", "facts"}
            and value["schema"] == ROOT_CAPABILITY_SCHEMA
            and valid_root_binding({"source": value["source"], "target": value["target"]})
            and value["source"] == binding["source"] and value["target"] == binding["target"]
            and type(value["facts"]) is dict and set(value["facts"]) == ROOT_CAPABILITY_FACTS
            and all(type(v) is bool for v in value["facts"].values()))


def run_json(*args: str, timeout: int = 30, role: str = "uia", gui_target=None, root_binding=None, product_role=None) -> dict:
    if role == "root" and not valid_root_binding(root_binding) or role != "root" and root_binding is not None:
        raise ValueError("Exact source-bound owned root request required")
    if gui_target is not None and (role != "observation" or not valid_gui_target(gui_target)):
        raise ValueError("Exact read-only GUI target required")
    if product_role is not None and (gui_target is None or type(product_role) is not str
                                    or product_role not in {"login", "splash", "updater-progress"}):
        raise ValueError("Exact owned product role required")
    if role not in {"probe", "uia", "observation", "root"} or type(timeout) is not int or not 1 <= timeout <= 120:
        raise ValueError("Bounded historical child role and timeout required")
    if role == "observation":
        source = {"commit": args[-3], "tree": args[-1]} if len(args) == 13 else {}
        if ((timeout != 15 if product_role is None else not 1 <= timeout <= 15) or set(source) != {"commit", "tree"}
                or any(re.fullmatch(r"[0-9a-f]{40}", x) is None for x in source.values())
                or tuple(args) != (observation_command(source, selfcheck=True) if args[8] == "--observer-selfcheck-worker"
                    else observation_command(source, targeted=True) if args[8] == "--targeted-windows-worker"
                    else observation_command(source, direct_baseline=True) if args[8] == "--observe-direct-baseline"
                    else observation_command(source))):
            raise ValueError("Fixed direct source-bound read-only observation worker required")
    if gui_target is not None and args[8] != "--observe-direct-baseline":
        raise ValueError("Direct target worker required")
    metadata = {"role": role, "timeout_seconds": timeout, "timed_out": False, "exit_code": None,
                "stdout_bytes": 0, "stderr_bytes": 0}
    if role == "observation":
        metadata["output_measured"] = False
    failure_observation = None

    def blocked(code):
        if role == "observation" and not metadata["output_measured"]:
            measure_observer_output(metadata, outgoing, errors)
        raise HistoricalChildFailure(code, dict(metadata), failure_observation=failure_observation) from None

    if role == "uia":
        if len(args) < 3 or args[:2] != ("winapp", "ui") or "ui." + args[2].replace("-", "_") not in UIA_OPERATIONS:
            raise ValueError("Read-only fixed WinApp operation required")
        metadata["operation"] = "ui." + args[2].replace("-", "_")
        executable = shutil.which("winapp", path=environment().get("PATH", environment().get("Path")))
        metadata["available"] = executable is not None
        if executable is None:
            blocked("child.start_failed")
        args = (executable, *args[1:])
    # As for CMS inspection, regular files avoid waiting on descendant-held pipes.
    # The cap bounds accepted/read output, not temporary disk growth before timeout.
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        try:
            if role == "observation":
                if product_role is not None:
                    observation_process(args, metadata, outgoing, errors, gui_target=gui_target, product_role=product_role)
                elif gui_target is not None:
                    observation_process(args, metadata, outgoing, errors, gui_target=gui_target)
                else:
                    observation_process(args, metadata, outgoing, errors)
            else:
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
        except Exception as exc:
            if role != "observation":
                raise
            kind = exc.kind if isinstance(exc, ObserverPrimitiveFailure) else type(exc).__name__
            metadata.update(observer_stage="runtime", exception_kind=kind if kind in PROBE_EXCEPTION_KINDS else "other",
                            observer_primitive=exc.code if isinstance(exc, ObserverPrimitiveFailure) else "worker.unclassified")
            if isinstance(exc, ObserverPrimitiveFailure):
                number = exc.os_error
                metadata["os_error"] = number if type(number) is int and 0 <= number < 2 ** 32 else None
            blocked("child.start_failed")
        if role == "observation":
            measure_observer_output(metadata, outgoing, errors)
            if not metadata["output_measured"]:
                if not metadata["timed_out"]:
                    metadata["observer_primitive"] = "output.measure"
                blocked("child.timeout" if metadata["timed_out"] else "child.start_failed")
        else:
            metadata["stdout_bytes"] = os.fstat(outgoing.fileno()).st_size
            metadata["stderr_bytes"] = os.fstat(errors.fileno()).st_size
        outgoing.seek(0)
        raw = outgoing.read(256 * 1024 + 1)
        if role == "uia" and metadata["stderr_bytes"] <= 4096:
            errors.seek(0)
            for line in errors.read(4096).splitlines():
                try:
                    envelope = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                error = envelope.get("error") if isinstance(envelope, dict) else None
                code = error.get("code") if isinstance(error, dict) else None
                if isinstance(code, str) and code in UIA_ERROR_CODES:
                    metadata["uia_error_code"] = code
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
    if role == "uia" and "uia_error_code" in metadata:
        blocked("child.uia_failed")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        if role == "observation":
            metadata["observer_primitive"] = "snapshot.json.parse"
        blocked("child.exit" if metadata["exit_code"] else "child.json_invalid")
    if role == "uia" and isinstance(value, dict) and isinstance(value.get("error"), dict):
        code = value["error"].get("code")
        if isinstance(code, str) and code in UIA_ERROR_CODES:
            metadata["uia_error_code"] = code
            blocked("child.uia_failed")
    if metadata["exit_code"]:
        failure = value.get("failure") if isinstance(value, dict) else None
        if (role == "observation" and isinstance(value, dict) and {"schema", "failure"} <= set(value) <= {"schema", "failure", "failure_observation"}
                and value["schema"] == WINDOW_OBSERVATION_SCHEMA and isinstance(failure, dict)
                and {"stage", "infrastructure_code", "exception_kind", "os_error"} <= set(failure)
                and set(failure) <= {"stage", "infrastructure_code", "exception_kind", "os_error", "observer_primitive", "observer_cleanup_primitive", "check_states", "name_scan", "target_root_facts", "target_nonmodal_diagnostics"}
                and ("target_root_facts" not in failure or valid_target_root_facts(failure["target_root_facts"]))
                and ("target_nonmodal_diagnostics" not in failure or valid_target_nonmodal_diagnostics(failure["target_nonmodal_diagnostics"]))
                and ("name_scan" not in failure or valid_name_scan(failure["name_scan"]))
                and ("check_states" not in failure or valid_check_states(failure["check_states"]))
                and ("observer_cleanup_primitive" not in failure or isinstance(failure["observer_cleanup_primitive"], str) and failure["observer_cleanup_primitive"] in OBSERVER_PRIMITIVES)
                and ("observer_primitive" not in failure or isinstance(failure["observer_primitive"], str)
                     and failure["observer_primitive"] in OBSERVER_PRIMITIVES)
                and isinstance(failure["stage"], str) and failure["stage"] in OBSERVER_STAGES
                and isinstance(failure["infrastructure_code"], str) and failure["infrastructure_code"] in INFRA_CODES
                and isinstance(failure["exception_kind"], str) and failure["exception_kind"] in PROBE_EXCEPTION_KINDS
                and (failure["os_error"] is None or type(failure["os_error"]) is int and 0 <= failure["os_error"] < 2 ** 32)):
            if "failure_observation" in value:
                try:
                    decode_failure_observation(value["failure_observation"], source)
                    failure_observation = value["failure_observation"]
                except (ValueError, TypeError, KeyError, RecursionError, zlib.error):
                    failure_observation = {"schema": FAILURE_PAIR_SCHEMA, "source": source, "evidence_debt": "invalid-transport"}
            metadata.update(observer_stage=failure["stage"], infrastructure_code=failure["infrastructure_code"],
                            exception_kind=failure["exception_kind"], os_error=failure["os_error"])
            for key in ("observer_primitive", "observer_cleanup_primitive", "check_states", "name_scan", "target_root_facts", "target_nonmodal_diagnostics"):
                if key in failure:
                    metadata[key] = failure[key]
            blocked("child.observation_failed")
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
        if role == "observation":
            metadata["observer_primitive"] = "snapshot.json.failure"
        blocked("child.exit")
    if not isinstance(value, dict) or "error" in value:
        if role == "observation":
            metadata["observer_primitive"] = "snapshot.json.envelope"
        blocked("child.json_invalid")
    if role == "probe" and not valid_probe_receipt(value):
        blocked("child.json_invalid")
    if role == "root" and not valid_root_receipt(value, root_binding):
        blocked("child.json_invalid")
    if role == "observation":
        selfcheck = args[8] == "--observer-selfcheck-worker"
        if selfcheck:
            if (set(value) != {"schema", "source", "passed"} or value["schema"] != OBSERVER_SELFCHECK_SCHEMA
                    or value["passed"] is not True or value["source"] != source):
                blocked("child.json_invalid")
        elif gui_target is not None:
            valid = (valid_product_gui_binding(value, source, gui_target, product_role) if product_role is not None
                     else valid_gui_binding(value, source, gui_target))
            if not valid:
                metadata["observer_primitive"] = "snapshot.json.envelope"
                blocked("child.json_invalid")
        elif set(value) != ({"schema", "source", "capture"} if args[8] == "--targeted-windows-worker"
                           else {"schema", "source", "snapshots"}):
            metadata["observer_primitive"] = "snapshot.json.envelope"
            blocked("child.json_invalid")
        value["observer_runtime"] = dict(metadata)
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


INFRA_CODES = {
    "desktop.api", "desktop.open", "desktop.name", "desktop.close", "windows.api", "windows.enumerate",
    "windows.owner", "windows.count", "window.api", "window.class", "window.kind", "baseline.capture",
    "guard.security", "guard.baseline", "guard.new_owner", "guard.process", "guard.setup_window", "guard.login_hwnd",
    "guard.paging_configuration",
    "process.track", "process.parent", "process.child_birth", "process.child_hash", "process.ancestry",
    "setup.hash", "setup.start", "setup.identity", "setup.timeout", "setup.exit", "install.image", "install.updater",
    "install.version", "install.auto_scan", "app.before_launch", "app.hash_before", "app.start", "app.identity",
    "app.inspect", "app.select", "app.hwnd", "app.unique_login", "app.login_timeout", "app.property",
    "app.visible_property", "app.profile", "app.close_owner", "app.close_api", "app.close_message", "app.close_timeout",
    "app.no_processes", "app.exit_timeout", "app.hash_after", "app.distinct_cold", "dpapi.distinct",
    "loopback.payload", "loopback.bind", "loopback.start", "loopback.shutdown", "loopback.shutdown_wait",
    "loopback.selfcheck", "loopback.health", "cleanup.identity", "cleanup.untracked", "cleanup.poll",
    "cleanup.terminate", "source.after", "dpapi.seed", "dpapi.read", "dpapi.receipt", "controller.identity",
    "guard.scan", "guard.children", "guard.windows", "app.value", "app.value_budget", "app.value_binding",
    "app.property_binding", "app.launcher_exit", "window.alive",
    "uia.tree_windows", "uia.tree_depth", "uia.tree_element", "uia.tree_hwnd", "uia.selector", "uia.unique",
    "setup.poll", "app.close_status", "cleanup.leftover", "controller.ownership", "app.birth",
    "guard.observe", "guard.session", "guard.identity", "guard.window_identity", "guard.snapshot", "guard.scope",
    "guard.budget", "guard.image_only", "guard.passive",
}
INFRA_FIELDS = {
    "condition", "win32_error", "needed_bytes", "buffer_bytes", "name_query_succeeded", "name_is_default",
    "handle_available", "session_id", "session_query_succeeded", "session_error", "station_available",
    "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default", "owner_query_failed",
    "window_count", "class_available", "class_is_tk", "class_is_qt", "title_is_expected", "pid", "hwnd",
    "same_pid", "same_birth", "same_image", "parent_verified", "birth_order_valid", "ancestry_depth",
    "security_count", "consent_count", "smartscreen_count", "securityhealthhost_count", "logonui_count",
    "tracked_count", "owner_tracked", "setup_image", "expected_hwnd", "timeout_seconds", "timed_out",
    "exit_code", "launched", "version_matches", "file_available", "match_count", "attempts", "enabled",
    "offscreen", "positive_dimensions", "type_matches", "element_mapping", "writer_pid", "reader_pid",
    "hash_matches", "payload_bytes", "bound_loopback", "thread_started", "app_count", "lookup_not_ready",
    "element_id_matches", "value_reads", "http_errors", "is_window", "ownership_verified",
    "tree_mapping", "elements_mapping", "depth", "element_count", "selector_valid",
    "manifest_received", "velopack_received", "selfcheck_manifest", "selfcheck_velopack", "app_manifest",
    "app_velopack", "other", "serving_alive", "serve_failed", "shutdown_failed",
    "session_active", "snapshot_stable", "identity_stable", "process_count", "scope_valid", "visible",
} | TARGET_ROOT_FACTS


def primitive_conditions(values: dict) -> dict:
    return {key: value for key, value in values.items() if key in INFRA_FIELDS
            and (value is None or type(value) is bool or type(value) is int and -(2 ** 31) <= value < 2 ** 64)}


class InfrastructureFailure(RuntimeError):
    def __init__(self, code: str, conditions: dict, exc: Exception | None = None):
        if code not in INFRA_CODES:
            raise ValueError("Fixed infrastructure phase required")
        kind = type(exc).__name__ if exc is not None else "RuntimeError"
        number = (getattr(exc, "winerror", None) or getattr(exc, "errno", None)) if exc is not None else None
        self.receipt = {"infrastructure_code": code, "conditions": primitive_conditions(conditions),
                        "exception_kind": kind if kind in PROBE_EXCEPTION_KINDS else "other",
                        "os_error": number if type(number) is int and 0 <= number < 2 ** 32 else None}
        if isinstance(exc, HistoricalChildFailure):
            self.receipt.update(exc.receipt)
        if isinstance(exc, ObserverPrimitiveFailure):
            self.receipt.update(exc.receipt)
        self.failure_observation = getattr(exc, "failure_observation", None)
        if isinstance(exc, passive.PassivePredicateFailure):
            self.receipt.update(ObserverPrimitiveFailure(exc.code, exc.original).receipt)
            if exc.cleanup:
                self.receipt["observer_cleanup_primitive"] = exc.cleanup[0]
        super().__init__(code)


def infrastructure_check(checks: dict, code: str, action, **conditions):
    if code not in INFRA_CODES:
        raise ValueError("Fixed infrastructure phase required")
    previous = checks.get(code, {})
    attempts = min(2 ** 31 - 1, previous.get("attempts", 0) + 1)
    row = {"state": "start", "attempts": attempts, "conditions": primitive_conditions(conditions)}
    checks[code] = row
    if attempts == 1:
        print(json.dumps({"historical_infrastructure": code, "state": "start"}), file=sys.stderr, flush=True)
    try:
        value = action()
    except LookupError:
        if code != "app.select":
            row["state"] = "failed"
            raise InfrastructureFailure(code, conditions, LookupError()) from None
        row.update(state="not_ready", conditions={"lookup_not_ready": True})
        raise
    except InfrastructureFailure as exc:
        row.update(state="failed", **exc.receipt)
        checks[code] = row
        raise
    except Exception as exc:
        observed = {**conditions, **checks.get(code, {}).get("conditions", {})}
        failure = InfrastructureFailure(code, observed, exc)
        row.update(state="failed", **failure.receipt)
        checks[code] = row
        print(json.dumps({"historical_infrastructure": code, "state": "failed"}), file=sys.stderr, flush=True)
        raise failure from None
    row["state"] = "complete"
    return value


def require_infrastructure(checks: dict, code: str, condition: bool, **readback) -> None:
    def assertion():
        if condition is not True:
            raise RuntimeError(code)
    infrastructure_check(checks, code, assertion, condition=condition is True, **readback)


def win32_error() -> int:
    return getattr(ctypes, "get_last_error", lambda: 0)()


def desktop_context(user32=None) -> dict:
    """Read only our process/session/borrowed desktop handles, never switch/unlock."""
    from ctypes import wintypes

    observed = {}
    try:
        if user32 is None:
            user32 = observer_call("snapshot.context.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
        user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        kernel32 = observer_call("snapshot.context.api", lambda: ctypes.WinDLL("kernel32", use_last_error=True))
        kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        session = wintypes.DWORD()
        ok = bool(observer_call("snapshot.context.session", lambda: kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))))
        if not ok:
            raise ObserverPrimitiveFailure("snapshot.context.session", OSError(win32_error(), "Session read failed"))
        observed.update(session_query_succeeded=ok, session_id=int(session.value) if ok else None,
                        session_error=0 if ok else win32_error())
        user32.GetProcessWindowStation.argtypes = []
        user32.GetProcessWindowStation.restype = wintypes.HANDLE
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        thread = observer_call("snapshot.context.thread_id", kernel32.GetCurrentThreadId)
        observer_require("snapshot.context.thread_id", type(thread) is int and thread > 0)
        for prefix, read, expected in (("station", user32.GetProcessWindowStation, "WinSta0"),
                ("thread", lambda: user32.GetThreadDesktop(thread), "Default")):
            handle = observer_call(f"snapshot.context.{prefix}_handle", read)
            if not handle:
                raise ObserverPrimitiveFailure(f"snapshot.context.{prefix}_handle", OSError(win32_error(), "Desktop handle read failed"))
            name = ctypes.create_unicode_buffer(256)
            needed = wintypes.DWORD()
            ok = bool(observer_call(f"snapshot.context.{prefix}_name", lambda handle=handle, name=name, needed=needed: user32.GetUserObjectInformationW(
                handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed))))
            if not ok:
                raise ObserverPrimitiveFailure(f"snapshot.context.{prefix}_name", OSError(win32_error(), "Desktop name read failed"))
            observer_require(f"snapshot.context.{prefix}_kind", name.value == expected)
            observed["station_available" if prefix == "station" else "thread_desktop_available"] = True
            observed["station_is_winsta0" if prefix == "station" else "thread_desktop_is_default"] = True
    except Exception as exc:
        raise exc if isinstance(exc, ObserverPrimitiveFailure) else ObserverPrimitiveFailure("snapshot.context.query", exc) from None
    return primitive_conditions(observed)


def record_observer_cleanup(primary, code):
    """Preserve the first failure while recording a fixed cleanup debt."""
    if isinstance(primary, (InfrastructureFailure, ObserverPrimitiveFailure)):
        primary.receipt.setdefault("observer_cleanup_primitive", code)
    elif isinstance(primary, passive.PassivePredicateFailure):
        primary.cleanup.append(code)


def default_desktop(checks: dict | None = None) -> None:
    from ctypes import wintypes

    checks = {} if checks is None else checks
    user32 = infrastructure_check(checks, "desktop.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL
    user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL
    context = desktop_context(user32)
    handle = observer_call("snapshot.desktop.open", lambda: user32.OpenInputDesktop(0, False, 1))  # DESKTOP_READOBJECTS; no switching/input.
    error = 0 if handle else win32_error()
    require_infrastructure(checks, "desktop.open", bool(handle), handle_available=bool(handle),
                           win32_error=error, **context)
    original_failure = None
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        ok = bool(observer_call("snapshot.desktop.name", lambda: user32.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed))))
        error = 0 if ok else win32_error()
        require_infrastructure(checks, "desktop.name", ok and name.value == "Default",
                               name_query_succeeded=ok, name_is_default=ok and name.value == "Default",
                               needed_bytes=int(needed.value), buffer_bytes=ctypes.sizeof(name), win32_error=error,
                               **context)
    except Exception as exc:
        original_failure = exc
        raise
    finally:
        try:
            closed = infrastructure_check(checks, "desktop.close", lambda: bool(observer_call("snapshot.desktop.close", lambda: user32.CloseDesktop(handle))),
                                           handle_available=bool(handle))
            error = 0 if closed else win32_error()
            require_infrastructure(checks, "desktop.close", closed, handle_available=bool(handle), win32_error=error)
        except InfrastructureFailure:
            if original_failure is None:
                raise
            record_observer_cleanup(original_failure, "snapshot.desktop.close")


def visible_windows(checks: dict | None = None) -> dict[int, int]:
    from ctypes import wintypes

    checks = {} if checks is None else checks
    user32 = infrastructure_check(checks, "windows.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    result, failed = {}, {}

    @callback_type
    def collect(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
                failed.update(owner_query_failed=True, win32_error=win32_error())
                return False
            if len(result) >= 256:
                failed.update(window_count=len(result) + 1)
                return False
            result[int(hwnd)] = int(pid.value)
        return True

    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    ok = bool(user32.EnumWindows(collect, 0))
    error = 0 if ok else win32_error()
    require_infrastructure(checks, "windows.owner", not failed.get("owner_query_failed", False), **failed)
    require_infrastructure(checks, "windows.count", "window_count" not in failed, window_count=len(result),
                           **{k: v for k, v in failed.items() if k != "window_count"})
    require_infrastructure(checks, "windows.enumerate", ok, window_count=len(result), win32_error=error)
    return result


WINDOW_OBSERVATION_SCHEMA = "costflow.historical_window_observation.v1"
TARGETED_OBSERVATION_SCHEMA = "costflow.targeted_windows_observation.v1"
WINDOW_SCOPES = {"silent-install", "login-visibility"}
OBSERVER_STAGES = {"runtime", "source-before", "snapshot-first", "snapshot-second", "source-after", "validation", "target-binding"}
OBSERVER_BOOTSTRAP = (
    "import runpy,sys,os,time,stat;from pathlib import Path\n"
    "r=Path(os.environ.pop('COSTFLOW_OBSERVER_READY'));a=Path(os.environ.pop('COSTFLOW_OBSERVER_ACK'))\n"
    "n=os.environ.pop('COSTFLOW_OBSERVER_NONCE');t=r.with_suffix('.writing');t.write_text(n,encoding='ascii');"
    "os.replace(t,r);d=time.monotonic()+12\n"
    "while not a.exists():\n"
    " if time.monotonic()>=d: raise RuntimeError('observer.ack_timeout')\n"
    " time.sleep(.01)\n"
    "with a.open('rb') as f:\n"
    " s=os.fstat(f.fileno())\n"
    " if not stat.S_ISREG(s.st_mode) or s.st_size!=len(n) or f.read(33)!=n.encode('ascii'):"
    " raise RuntimeError('observer.ack_nonce')\n"
    "sys.path.append(sys.argv.pop(1));sys.argv.pop(0);runpy.run_path(sys.argv[0],run_name='__main__')"
)
OBSERVER_SELFCHECK_SCHEMA = "costflow.windows_observer_launch_selfcheck.v1"


def local_image_path(raw: str) -> Path:
    """Reject remote/device/reparse paths before resolution or image reads."""
    observer_require("path.literal", isinstance(raw, str) and 0 < len(raw) <= 1024
                     and not raw.startswith(("\\\\", "//")) and "\x00" not in raw
                     and ".." not in re.split(r"[\\/]", raw))
    path = Path(raw)
    observer_require("path.absolute", path.is_absolute())
    if sys.platform == "win32":
        from ctypes import wintypes
        observer_require("path.drive", re.match(r"^[A-Za-z]:[\\/]", raw) is not None)
        api = observer_call("path.api", lambda: ctypes.WinDLL("kernel32", use_last_error=True))
        api.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        api.GetDriveTypeW.restype = wintypes.UINT
        api.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
        api.GetFileAttributesW.restype = wintypes.DWORD
        observer_require("path.volume", observer_call("path.volume", lambda: api.GetDriveTypeW(path.anchor)) == 3)
        for component in (*reversed(path.parents), path):
            attrs = observer_call("path.attributes", lambda component=component: api.GetFileAttributesW(str(component)))
            observer_require("path.readable", attrs != 0xffffffff)
            observer_require("path.reparse", not attrs & 0x400)
    else:
        observer_require("path.symlink", not observer_call("path.symlink", lambda:
                         any(p.is_symlink() for p in (*reversed(path.parents), path))))
    return path


def observation_command(source: dict, *, selfcheck: bool = False, targeted: bool = False,
                        direct_baseline: bool = False) -> tuple[str, ...]:
    if any(type(v) is not bool for v in (selfcheck, targeted, direct_baseline)) or sum((selfcheck, targeted, direct_baseline)) > 1:
        raise ValueError("Separate read-only worker modes required")
    base = observer_call("command.base", lambda: local_image_path(sys._base_executable))
    site = observer_call("command.site", lambda: local_image_path(sysconfig.get_path("purelib")))
    observer_require("command.venv", sys.prefix != sys.base_prefix)
    observer_require("command.site_directory", observer_call("command.site_directory", site.is_dir))
    observer_require("command.overrides", not observer_path_overrides(base))
    base_image = observer_call("command.base_image", lambda: python_image(str(base)))
    controller_image = observer_call("command.controller_image", lambda: python_process(os.getpid())["image"])
    observer_require("command.image_binding", base_image == controller_image)
    # Direct base worker, never the Windows venv redirector. -S prevents .pth execution.
    return (str(base), "-I", "-S", "-B", "-c", OBSERVER_BOOTSTRAP, str(site), str(Path(__file__).resolve()),
            "--observer-selfcheck-worker" if selfcheck else "--targeted-windows-worker" if targeted else
            "--observe-direct-baseline" if direct_baseline else "--observe-windows",
            "--source-commit", source["commit"], "--source-tree", source["tree"])


def observer_path_overrides(base: Path) -> bool:
    configs = {base.parent / "pyvenv.cfg", base.parent.parent / "pyvenv.cfg"}
    directories = {base.parent}
    if sys.platform == "win32":
        from ctypes import wintypes
        api = observer_call("overrides.api", lambda: ctypes.WinDLL("kernel32", use_last_error=True))
        api.GetModuleFileNameW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD]
        api.GetModuleFileNameW.restype = wintypes.DWORD
        handle = getattr(sys, "dllhandle", None)
        buffer = ctypes.create_unicode_buffer(1024)
        n = observer_call("overrides.dll", lambda: api.GetModuleFileNameW(handle, buffer, len(buffer))) if handle else 0
        observer_require("overrides.dll_path", 0 < n < len(buffer) - 1)
        directories.add(local_image_path(buffer.value).parent)
    for config in configs:
        try:
            observer_call("overrides.config", config.lstat)
        except ObserverPrimitiveFailure as exc:
            if exc.kind == "FileNotFoundError":
                continue
            raise
        return True
    return observer_call("overrides.enumerate", lambda:
                         any(p.name.casefold().endswith("._pth") for directory in directories for p in directory.iterdir()))


def observation_process(args, metadata: dict, outgoing, errors, *, gui_target=None, product_role=None) -> None:
    """Keep the proven owned-Popen lifecycle; verify the exact direct Python worker."""
    deadline = time.monotonic() + metadata["timeout_seconds"]
    barrier = observer_call("barrier.create", lambda: tempfile.TemporaryDirectory(prefix="costflow-observer-barrier-"))
    primary = None
    try:
        ready, ack = Path(barrier.name) / "ready", Path(barrier.name) / "ack"
        nonce = uuid.uuid4().hex
        env = {**environment(), "COSTFLOW_OBSERVER_READY": str(ready),
               "COSTFLOW_OBSERVER_ACK": str(ack), "COSTFLOW_OBSERVER_NONCE": nonce}
        env.pop("COSTFLOW_OBSERVER_GUI_TARGET", None)
        if gui_target is not None:
            if not valid_gui_target(gui_target) or len(args) != 13 or args[8] != "--observe-direct-baseline":
                raise ValueError("Exact direct GUI target required")
            request = {"source": {"commit": args[-3], "tree": args[-1]}, "target": gui_target}
            if product_role is not None:
                observer_require("snapshot.json.envelope", product_role in {"login", "splash", "updater-progress"})
                request["product_role"] = product_role
            env["COSTFLOW_OBSERVER_GUI_TARGET"] = json.dumps(request, sort_keys=True)
        child = observer_call("worker.start", lambda: subprocess.Popen(
            args, cwd=ROOT, env=env, shell=False, stdin=subprocess.DEVNULL, stdout=outgoing, stderr=errors))
        _verify_observation_process(child, args, metadata, deadline, ready, ack, nonce)
    except Exception as exc:
        primary = exc
        raise
    finally:
        try:
            observer_call("barrier.cleanup", barrier.cleanup)
        except ObserverPrimitiveFailure as exc:
            metadata["barrier_cleanup_primitive"] = exc.code
            if primary is None and not metadata["timed_out"]:
                raise


def _verify_observation_process(child, args, metadata, deadline, ready, ack, nonce):
    metadata.update(worker_pid=child.pid, direct_worker=False, worker_reaped=False, worker_terminated=False)
    primary = None
    try:
        psutil = observer_call("worker.dependencies", lambda: __import__("psutil"))
        # Ready is only a scheduling barrier; the exact owned handle still needs every identity check.
        while not observer_call("worker.ready_poll", ready.exists):
            observer_require("worker.early_exit", observer_call("worker.poll", child.poll) is None)
            observer_require("worker.ready_budget", time.monotonic() < deadline)
            time.sleep(min(.01, max(0, deadline - time.monotonic())))
        raw = observer_call("worker.ready_read", lambda: ready.open("rb"))
        with raw:
            shape = observer_call("worker.ready_shape", lambda: os.fstat(raw.fileno()))
            observer_require("worker.ready_shape", stat.S_ISREG(shape.st_mode) and shape.st_size == len(nonce))
            observed_nonce = observer_call("worker.ready_read", lambda: raw.read(33))
        observer_require("worker.ready_nonce", observed_nonce == nonce.encode("ascii"))
        metadata["worker_ready"] = True
        observer_require("worker.early_exit", observer_call("worker.poll", child.poll) is None)
        proof = observer_call("worker.identity_initial", lambda: observed_process(child.pid, deadline))
        process = observer_call("worker.inspect", lambda: psutil.Process(child.pid))
        command = observer_call("worker.argv_read", process.cmdline)
        metadata["image_same"] = Path(proof["path"]) == Path(args[0])
        observer_require("worker.image_path", metadata["image_same"])
        expected = observer_call("worker.expected_image", lambda: python_image(args[0]))
        metadata["hash_same"] = proof["sha256"] == expected["sha256"]
        observer_require("worker.image_hash", metadata["hash_same"])
        metadata["parent_same"] = observer_call("worker.parent_read", process.ppid) == os.getpid()
        observer_require("worker.parent", metadata["parent_same"])
        verify_observer_argv(command, args, metadata)
        readback = observer_call("worker.identity_reread", lambda: observed_process(child.pid, deadline))
        metadata["birth_stable"] = readback["created"] == proof["created"]
        observer_require("worker.identity_match", readback == proof)
        controller = observer_call("worker.controller", lambda: python_process(os.getpid()))
        metadata.update(direct_worker=True, worker_image_sha256=proof["sha256"], worker_created=proof["created"],
                        worker_image_path=proof["path"], controller_pid=controller["pid"], controller_created=controller["created"])
        def acknowledge():
            temporary = ack.with_suffix(".writing")
            temporary.write_text(nonce, encoding="ascii")
            os.replace(temporary, ack)
        observer_call("worker.ack", acknowledge)
        try:
            metadata["exit_code"] = child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            metadata["timed_out"] = True
        except Exception as exc:
            raise ObserverPrimitiveFailure("worker.wait", exc) from None
    except Exception as exc:
        primary = exc
        raise
    finally:
        # As in the proven inventory launcher, only this Popen-owned handle is killed/reaped.
        cleanup = None
        try:
            if observer_call("worker.cleanup_poll", child.poll) is None:
                observer_call("worker.kill", child.kill)
                metadata["worker_terminated"] = True
        except ObserverPrimitiveFailure as exc:
            cleanup = exc
        try:
            metadata["exit_code"] = observer_call("worker.reap", lambda: child.wait(timeout=5))
            metadata["worker_reaped"] = True
        except ObserverPrimitiveFailure as exc:
            cleanup = cleanup or exc
        if cleanup is not None:
            metadata["observer_cleanup_primitive"] = cleanup.code
            if primary is None and not metadata["timed_out"]:
                raise cleanup


STABILITY_FIELDS = {
    "window": ("hwnd", "tid", "pid", "visible", "owner_hwnd", "class_sha256"),
    "process": ("pid", "created", "path", "sha256", "session_id"),
    "context": ("shell_hwnd", "console_hwnd", "windows_directory", "program_files"),
    "metadata": ("class", "root_owner_hwnd", "parent_hwnd", "rect", "cloaked", "dpi_awareness",
                 "screen_intersects", "foreground", "geometry_errors", "uia", "error"),
    "uia": (*passive.PROPERTIES, "root_only", "property_errors", "descendant_scan", "body", "private_name", "descendant_witness", "error"),
    "signer": ("trusted", "microsoft_leaf", "leaf_sha256", "state_closed", "policy", "status", "error"),
    "snapshot": ("session_id", "desktop", "active", "windows", "processes", "security", "passive"),
    "security": tuple(sorted(SECURITY_PROCESSES)),
}
OBSERVER_PRIMITIVES.update({"snapshot.inventory.schema", "snapshot.inventory.name"})
OBSERVER_PRIMITIVES.update(f"owned.handle.{suffix}" for suffix in
                           ("api", "pid", "times", "image", "open", "close", "binding", "launcher"))
OBSERVER_PRIMITIVES.update(f"snapshot.stable.{group}.{field}" for group, fields in STABILITY_FIELDS.items()
                           for field in (*fields, "coverage", "shape"))


def stability_predicate(left, right, group):
    if left == right:
        return None
    if not isinstance(left, dict) or not isinstance(right, dict) or set(left) != set(right):
        return f"snapshot.stable.{group}.coverage"
    for field in STABILITY_FIELDS[group]:
        if left.get(field) != right.get(field):
            if group == "snapshot" and field in {"windows", "processes"}:
                return map_stability_predicate(left[field], right[field], "window" if field == "windows" else "process")
            if group == "snapshot" and field == "security":
                return stability_predicate(left[field], right[field], "security")
            if group == "snapshot" and field == "passive":
                return passive_stability_predicate(left[field], right[field])
            if group == "metadata" and field == "uia":
                return stability_predicate(left[field], right[field], "uia")
            return f"snapshot.stable.{group}.{field}"
    return f"snapshot.stable.{group}.shape"


def map_stability_predicate(left, right, group):
    if not isinstance(left, dict) or not isinstance(right, dict) or set(left) != set(right):
        return f"snapshot.stable.{group}.coverage"
    for key in left:
        if left[key] != right[key]:
            return stability_predicate(left[key], right[key], group)
    return f"snapshot.stable.{group}.shape"


def passive_stability_predicate(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict) or set(left) != set(right):
        return "snapshot.stable.metadata.coverage"
    if left.get("context") != right.get("context"):
        return stability_predicate(left.get("context"), right.get("context"), "context")
    for field, group in (("windows", "metadata"), ("signers", "signer")):
        if left.get(field) != right.get(field):
            return map_stability_predicate(left.get(field), right.get(field), group)
    return "snapshot.stable.metadata.shape"


def require_stable(checks, code, left, right, group, *, mapping=False, failure_context=None, **conditions):
    predicate = (passive_stability_predicate(left, right) if group == "passive" else
                 map_stability_predicate(left, right, group) if mapping else stability_predicate(left, right, group)) if left != right else None
    if predicate and failure_context is not None:
        capture_comparison(failure_context, left, right, group)
    infrastructure_check(checks, code, lambda: observer_require(predicate, False) if predicate else None,
                         identity_stable=left == right, **conditions)


def valid_check_states(value):
    return (isinstance(value, dict) and len(value) <= len(INFRA_CODES)
            and all(isinstance(code, str) and code in INFRA_CODES
                    and isinstance(row, dict) and set(row) == {"state", "attempts"}
                    and isinstance(row["state"], str) and row["state"] in {"start", "complete", "failed", "not_ready"}
                    and type(row["attempts"]) is int and 1 <= row["attempts"] < 2**31
                    for code, row in value.items()))


def safe_check_states(checks):
    value = {code: {"state": row.get("state"), "attempts": row.get("attempts")}
             for code, row in checks.items() if code in INFRA_CODES}
    return value if valid_check_states(value) else {}


def stability_differences(left, right):
    """Bounded private paths and pair-side presence; missing never means null."""
    rows, visited = [], 0
    def scalar(value):
        return value if value is None or type(value) in (bool, int, float, str) else {"kind": type(value).__name__, "members": len(value)}
    def walk(a, b, path, present_a=True, present_b=True):
        nonlocal visited
        visited += 1
        if len(rows) >= 16 or visited > 32768 or len(path) > 24:
            return
        if present_a == present_b and a == b:
            return
        if present_a and present_b and type(a) is type(b) and isinstance(a, dict):
            for key in sorted(set(a) | set(b)):
                walk(a.get(key), b.get(key), [*path, key], key in a, key in b)
            return
        if present_a and present_b and type(a) is type(b) and isinstance(a, list):
            for index in range(max(len(a), len(b))):
                walk(a[index] if index < len(a) else None, b[index] if index < len(b) else None,
                     [*path, index], index < len(a), index < len(b))
            return
        rows.append({"path": path, "left_present": present_a, "right_present": present_b,
                     "left": scalar(a), "right": scalar(b)})
    walk(left, right, [])
    return rows


def capture_comparison(context, left, right, group):
    comparison = {"group": group, "left": left, "right": right, "differences": [], "difference_state": "capture-failed"}
    context["comparison"] = comparison
    try:
        comparison.update(differences=stability_differences(left, right), difference_state="complete")
    except Exception:
        pass  # Secondary evidence debt must not replace the actual guard failure.


def pack_failure_observation(context):
    """One private, lossless transport copy within the existing observer cap."""
    source, scope, stage = context["source"], context["scope"], context["stage"]
    samples, prior = context.get("samples", []), context.get("prior_snapshots", [])
    comparison = context.get("comparison")
    debt = "none"
    data = {"source": source, "scope": scope, "stage": stage, "samples": samples,
            "prior_snapshots": prior, "comparison": comparison}
    def encode(value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        compressed = zlib.compress(raw)
        packet = {"schema": FAILURE_PAIR_SCHEMA, "source": source, "scope": scope, "stage": stage,
            "actual_samples": len(samples), "prior_snapshots_count": len(prior),
            "coverage": "full" if debt == "none" else "limited", "evidence_debt": debt,
            "encoding": "zlib-base64", "raw_bytes": len(raw), "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "compressed_bytes": len(compressed), "payload": base64.b64encode(compressed).decode("ascii")}
        return raw, packet
    try:
        raw, packet = encode(data)
        if len(raw) > MAX_RECEIPT:
            debt = "raw-cap"
        elif len(json.dumps(packet).encode()) > FAILURE_PAIR_WIRE_CAP:
            debt = "wire-cap"
        else:
            return packet
    except Exception:
        debt = "encoding-failed"
    # No gate success is inferred from reduced evidence. Keep the first failure,
    # counts and concrete differences even if full samples exceed existing caps.
    data.update(samples=[], prior_snapshots=[], comparison=None if comparison is None else {
        "group": comparison["group"], "left": None, "right": None, "differences": comparison["differences"],
        **({"difference_state": comparison["difference_state"]} if "difference_state" in comparison else {})})
    try:
        raw, packet = encode(data)
    except (ValueError, TypeError, RecursionError):
        data["comparison"] = None
        raw, packet = encode(data)
    if len(raw) > MAX_RECEIPT or len(json.dumps(packet).encode()) > FAILURE_PAIR_WIRE_CAP:
        data["comparison"] = None
        raw, packet = encode(data)
    return packet


def decode_failure_observation(packet, source):
    """Evidence validation only; never an observation/admission substitute."""
    if type(packet) is dict and packet.get("schema") == FAILURE_PAIR_SCHEMA and packet.get("source") == source:
        if set(packet) == {"schema", "source", "evidence_debt"} and packet["evidence_debt"] == "capture-error":
            return None
        if (set(packet) == {"schema", "source", "evidence_debt", "actual_samples"}
                and packet["evidence_debt"] == "receipt-cap" and type(packet["actual_samples"]) is int
                and 0 <= packet["actual_samples"] <= 2):
            return None
    fields = {"schema", "source", "scope", "stage", "actual_samples", "prior_snapshots_count", "coverage",
              "evidence_debt", "encoding", "raw_bytes", "raw_sha256", "compressed_bytes", "payload"}
    if (type(packet) is not dict or set(packet) != fields or packet["schema"] != FAILURE_PAIR_SCHEMA
            or packet["source"] != source or packet["scope"] not in FAILURE_PAIR_SCOPES
            or packet["stage"] not in OBSERVER_STAGES or packet["encoding"] != "zlib-base64"
            or type(packet["actual_samples"]) is not int or not 0 <= packet["actual_samples"] <= 2
            or type(packet["prior_snapshots_count"]) is not int or not 0 <= packet["prior_snapshots_count"] <= 2
            or packet["coverage"] not in {"full", "limited"}
            or packet["evidence_debt"] not in {"none", "raw-cap", "wire-cap", "encoding-failed"}
            or (packet["coverage"] == "full") != (packet["evidence_debt"] == "none")
            or type(packet["raw_bytes"]) is not int or not 0 < packet["raw_bytes"] <= MAX_RECEIPT
            or type(packet["compressed_bytes"]) is not int or not 0 < packet["compressed_bytes"] <= FAILURE_PAIR_WIRE_CAP
            or not isinstance(packet["raw_sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", packet["raw_sha256"]) is None
            or not isinstance(packet["payload"], str) or len(packet["payload"]) > FAILURE_PAIR_WIRE_CAP
            or len(json.dumps(packet).encode()) > FAILURE_PAIR_WIRE_CAP):
        raise ValueError("Invalid private failure observation envelope")
    compressed = base64.b64decode(packet["payload"], validate=True)
    if len(compressed) != packet["compressed_bytes"]:
        raise ValueError("Private failure observation compressed size mismatch")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(compressed, MAX_RECEIPT + 1)
    if (len(raw) != packet["raw_bytes"] or len(raw) > MAX_RECEIPT or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail or hashlib.sha256(raw).hexdigest() != packet["raw_sha256"]):
        raise ValueError("Private failure observation stream binding mismatch")
    data = json.loads(raw)
    if (type(data) is not dict or set(data) != {"source", "scope", "stage", "samples", "prior_snapshots", "comparison"}
            or data["source"] != source or data["scope"] != packet["scope"] or data["stage"] != packet["stage"]
            or type(data["samples"]) is not list or not all(type(s) is dict for s in data["samples"])
            or type(data["prior_snapshots"]) is not list or not all(type(s) is dict for s in data["prior_snapshots"])
            or (len(data["samples"]) != packet["actual_samples"] or len(data["prior_snapshots"]) != packet["prior_snapshots_count"])
                and packet["coverage"] == "full"
            or packet["coverage"] == "limited" and (data["samples"] or data["prior_snapshots"])):
        raise ValueError("Invalid private captured sample counts")
    comparison = data["comparison"]
    if comparison is not None and (type(comparison) is not dict or not {"group", "left", "right", "differences"} <= set(comparison) <= {"group", "left", "right", "differences", "difference_state"}
            or "difference_state" in comparison and comparison["difference_state"] not in {"complete", "capture-failed"}
            or comparison["group"] not in {*STABILITY_FIELDS, "passive"} or type(comparison["differences"]) is not list
            or len(comparison["differences"]) > 16 or any(type(row) is not dict or set(row) !=
                {"path", "left_present", "right_present", "left", "right"}
                or type(row["path"]) is not list or len(row["path"]) > 24
                or any(type(part) not in {str, int} for part in row["path"])
                or type(row["left_present"]) is not bool or type(row["right_present"]) is not bool
                for row in comparison["differences"])):
        raise ValueError("Invalid private comparison differences")
    return data


def attach_failure_observation(result, context):
    """Keep one private peer without growing the existing final receipt cap."""
    try:
        packet = context.get("encoded") or pack_failure_observation(context)
    except Exception:
        packet = {"schema": FAILURE_PAIR_SCHEMA, "source": context.get("source"), "evidence_debt": "capture-error"}
    result["failure_observation"] = packet
    if len((json.dumps(result, sort_keys=True) + "\n").encode()) > MAX_RECEIPT:
        result["failure_observation"] = {"schema": FAILURE_PAIR_SCHEMA, "source": context.get("source"), "evidence_debt": "receipt-cap",
                                         "actual_samples": len(context.get("samples", []))}
        if len((json.dumps(result, sort_keys=True) + "\n").encode()) > MAX_RECEIPT:
            # Only when even the fixed debt marker cannot fit. The existing base
            # receipt still determines its own cap outcome; primary failure stays.
            del result["failure_observation"]


def execute_window_observer(source: dict, *, selfcheck: bool = False, direct_baseline: bool = False) -> dict:
    if type(direct_baseline) is not bool or selfcheck and direct_baseline:
        raise ValueError("Separate read-only worker modes required")
    stage, checks, deadline = "runtime", {}, time.monotonic() + 12
    context = {"source": source, "scope": "observer-snapshots", "stage": stage, "samples": [],
               "prior_snapshots": [], "comparison": None} if direct_baseline else None
    try:
        observer_call("snapshot.runtime.python", cloud_dev.check_python)
        observer_call("snapshot.runtime.locks", cloud_dev.check_locks)
        stage = "source-before"
        observer_call("snapshot.source.before", lambda: selfcheck_source(source))
        if selfcheck:
            stage = "source-after"
            observer_call("snapshot.source.after", lambda: selfcheck_source(source))
            observation_budget(deadline)
            return {"schema": OBSERVER_SELFCHECK_SCHEMA, "source": source, "passed": True}
        if direct_baseline and "COSTFLOW_OBSERVER_GUI_TARGET" in os.environ:
            stage = "target-binding"
            raw_request = os.environ["COSTFLOW_OBSERVER_GUI_TARGET"]
            observer_require("snapshot.json.envelope", len(raw_request) <= 8192)
            request = observer_call("snapshot.json.envelope", lambda: json.loads(raw_request))
            observer_require("snapshot.json.envelope", type(request) is dict
                and set(request) in ({"source", "target"}, {"source", "target", "product_role"})
                and ("product_role" not in request or type(request["product_role"]) is str
                     and request["product_role"] in {"login", "splash", "updater-progress"})
                and request["source"] == source and valid_gui_target(request["target"]))
            target = request["target"]
            binding = hold_owned_handle(target["pid"], Path(target["path"]))
            primary = None
            try:
                observer_require("owned.handle.binding", binding["identity"]["creation"] == target["native_creation_filetime"])
                bind = bind_product_gui_target if "product_role" in request else bind_gui_target
                options = {"product_role": request["product_role"]} if "product_role" in request else {}
                native_binding = bind(target["hwnd"], target["pid"], (target["created"], Path(target["path"])),
                    {"bytes": target["bytes"], "sha256": target["sha256"]}, binding, checks, deadline=deadline, **options)
            except Exception as exc:
                primary = exc
                raise
            finally:
                try:
                    close_owned_handle(binding)
                except ObserverPrimitiveFailure as cleanup:
                    if primary is None:
                        raise
                    record_observer_cleanup(primary, cleanup.code)
            observer_call("snapshot.source.after", lambda: selfcheck_source(source))
            observation_budget(deadline)
            result = {"schema": "costflow.bound_gui_target.v1", "source": source, "target": target,
                    "native_binding": list(native_binding), "bound": True,
                    "target_root_facts": {key: checks["guard.passive"]["conditions"][key] for key in TARGET_ROOT_FACTS},
                    "target_nonmodal_diagnostics": checks["guard.passive"]["target_nonmodal_diagnostics"]}
            if "product_role" in request:
                result.update(schema="costflow.bound_product_target.v1", product_role=request["product_role"])
            return result
        stage = "snapshot-first"
        if context is not None:
            context["stage"] = stage
        observe = (lambda: native_window_observation(checks, deadline, direct_baseline=True, failure_context=context)) if direct_baseline else (lambda: native_window_observation(checks, deadline))
        first = observe()
        if context is not None:
            context.update(scope="observer-snapshots", samples=[first], prior_snapshots=[])
        stage = "snapshot-second"
        if context is not None:
            context.update(stage=stage, prior_snapshots=[first])
        second = observe()
        if context is not None:
            context.update(scope="observer-snapshots", samples=[first, second], prior_snapshots=[], comparison=None)
        stage = "source-after"
        observer_call("snapshot.source.after", lambda: selfcheck_source(source))
        observation_budget(deadline)
        stage = "validation"
        value = {"schema": WINDOW_OBSERVATION_SCHEMA, "source": source, "snapshots": [first, second]}
        validate_window_observation(value, source, direct_baseline=True, failure_context=context) if direct_baseline else validate_window_observation(value, source)
        return value
    except Exception as exc:
        code = exc.receipt["infrastructure_code"] if isinstance(exc, InfrastructureFailure) else "guard.observe"
        classified = exc if isinstance(exc, (InfrastructureFailure, ObserverPrimitiveFailure, passive.PassivePredicateFailure)) else ObserverPrimitiveFailure("snapshot.unclassified", exc)
        failed = exc.receipt if isinstance(exc, InfrastructureFailure) else InfrastructureFailure(code, {}, classified).receipt
        failure = {"stage": stage, "infrastructure_code": code,
                   "exception_kind": failed["exception_kind"], "os_error": failed["os_error"]}
        for key in ("observer_primitive", "observer_cleanup_primitive", "name_scan"):
            if key in failed:
                failure[key] = failed[key]
        failure["check_states"] = safe_check_states(checks)
        facts = {key: checks.get("guard.passive", {}).get("conditions", {}).get(key) for key in TARGET_ROOT_FACTS}
        if stage == "target-binding" and valid_target_root_facts(facts):
            failure["target_root_facts"] = facts
        diagnostics = checks.get("guard.passive", {}).get("target_nonmodal_diagnostics")
        if stage == "target-binding" and valid_target_nonmodal_diagnostics(diagnostics):
            failure["target_nonmodal_diagnostics"] = diagnostics
        result = {"schema": WINDOW_OBSERVATION_SCHEMA, "failure": failure}
        if context is not None:
            context["stage"] = stage
            attach_failure_observation(result, context)
        return result


def selfcheck_source(source: dict):
    previous = cloud_dev.GIT_PREFLIGHT_TIMEOUT
    try:
        cloud_dev.GIT_PREFLIGHT_TIMEOUT = min(previous, 3)
        return cloud_dev.check_source(**source)
    finally:
        cloud_dev.GIT_PREFLIGHT_TIMEOUT = previous


def observer_launch_selfcheck(source: dict, output: str) -> dict:
    """Exercise the exact launch only, before any historical assets or product prerequisites."""
    cloud_dev.check_python()
    cloud_dev.check_locks()
    selfcheck_source(source)
    destination = cloud_dev.fresh_output(output)
    checks = {}
    result = {"schema": OBSERVER_SELFCHECK_SCHEMA, "source": source, "passed": False, "failure": None,
              "infrastructure_checks": checks, "window_observation_executed": False,
              "product_assets_accessed": False, "product_executed": False, "profile_accessed": False,
              "trust_store_changed": False, "private_key_used": False, "release_qualified": False,
              "caps": {"source_command_seconds": 3, "worker_parent_seconds": 15, "owned_reap_seconds": 5}}
    try:
        value = infrastructure_check(checks, "guard.observe", lambda: run_json(
            *observation_command(source, selfcheck=True), role="observation", timeout=15))
        result["observer_runtime"] = value["observer_runtime"]
        result["passed"] = True
    except InfrastructureFailure as exc:
        result["failure"] = exc.receipt
    finally:
        try:
            infrastructure_check(checks, "source.after", lambda: selfcheck_source(source))
        except InfrastructureFailure as exc:
            result["passed"] = False
            result["failure"] = result["failure"] or exc.receipt
        encoded = (json.dumps(result, sort_keys=True) + "\n").encode()
        if len(encoded) > MAX_RECEIPT:
            raise RuntimeError("Observer selfcheck receipt exceeds 1MiB")
        (destination / "receipt.json").write_bytes(encoded)
    return result


TARGET_CLASSES = {"performance": "#32770", "desktop": "Progman", "taskbar": "Shell_TrayWnd",
                  "terminal": "CASCADIA_HOSTING_WINDOW_CLASS"}


def targeted_role(name, path, context):
    """Selection only; a filename never grants trust or a passive-role exemption."""
    return passive.baseline_body_role(name, path, context)


def targeted_error(exc):
    if isinstance(exc, HistoricalChildFailure):
        return dict(exc.receipt)
    if isinstance(exc, passive.PassivePredicateFailure):
        return passive.failure(exc)
    failure = exc.receipt if isinstance(exc, InfrastructureFailure) else InfrastructureFailure(
        "guard.observe", {}, exc if isinstance(exc, ObserverPrimitiveFailure) else
        ObserverPrimitiveFailure("snapshot.unclassified", exc)).receipt
    return public_failure_summary(failure)


def targeted_parent(pid, child, deadline):
    """One immediate parent only, with fresh child/parent identity readbacks."""
    import psutil
    result = {"state": "unavailable", "depth": 1}
    try:
        parent_pid = observer_call("worker.parent_read", lambda: psutil.Process(pid).ppid())
        result["pid"] = parent_pid
        if not parent_pid:
            result["reason"] = "no_parent"
            return result
        before = observed_process(parent_pid, deadline)
        result["process"] = before
        try:
            result["signer"] = passive.microsoft_trust(before["path"])
        except Exception as exc:
            result["signer"] = {"error": targeted_error(exc)}
        child_after = observed_process(pid, deadline)
        parent_after = observed_process(parent_pid, deadline)
        parent_readback = observer_call("worker.parent_read", lambda: psutil.Process(pid).ppid())
        result.update(child_readback=child_after, parent_readback=parent_after, parent_pid_readback=parent_readback)
        stable = (child_after == child and before == parent_after and before["created"] <= child["created"]
                  and parent_readback == parent_pid)
        result.update(state="measured" if stable else "changed", stable=stable)
    except Exception as exc:
        result["error"] = targeted_error(exc)
    return result


def targeted_native_capture(capture, checks, deadline):
    """Enumerate only to select four finite roots; no process inventory or arbitrary captions."""
    from ctypes import wintypes

    import psutil

    default_desktop(checks)
    context = desktop_context()
    observer_require("snapshot.context.session", context.get("session_query_succeeded") is True
                     and local_session_active(context["session_id"]) is True)
    native = passive.native_context()
    capture["context"] = native
    capture["session_id"] = context["session_id"]
    api = ctypes.WinDLL("user32", use_last_error=True)
    api.OpenInputDesktop.argtypes, api.OpenInputDesktop.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    api.CloseDesktop.argtypes, api.CloseDesktop.restype = [wintypes.HANDLE], wintypes.BOOL
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    api.EnumDesktopWindows.argtypes, api.EnumDesktopWindows.restype = [wintypes.HANDLE, callback_type, wintypes.LPARAM], wintypes.BOOL
    api.IsWindow.argtypes, api.IsWindow.restype = [wintypes.HWND], wintypes.BOOL
    api.IsWindowVisible.argtypes, api.IsWindowVisible.restype = [wintypes.HWND], wintypes.BOOL
    api.GetWindowThreadProcessId.argtypes, api.GetWindowThreadProcessId.restype = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD
    api.GetClassNameW.argtypes, api.GetClassNameW.restype = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int
    api.GetWindow.argtypes, api.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    api.GetWindowTextLengthW.argtypes, api.GetWindowTextLengthW.restype = [wintypes.HWND], ctypes.c_int
    api.GetWindowTextW.argtypes, api.GetWindowTextW.restype = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int
    handle = observer_call("snapshot.desktop.open", lambda: api.OpenInputDesktop(0, False, 1))
    observer_require("snapshot.desktop.open", bool(handle))
    primary = None
    def binding(hwnd):
        observation_budget(deadline)
        observer_require("snapshot.window.alive", bool(api.IsWindow(hwnd)))
        pid, name = wintypes.DWORD(), ctypes.create_unicode_buffer(256)
        tid = int(api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))
        n = api.GetClassNameW(hwnd, name, len(name))
        observer_require("snapshot.window.class", 0 < n < 255)
        observer_require("snapshot.window.pid", bool(pid.value and tid))
        ctypes.set_last_error(0)
        owner = int(api.GetWindow(hwnd, 4) or 0)
        observer_require("snapshot.window.owner", bool(owner) or win32_error() == 0)
        return {"hwnd": int(hwnd), "tid": tid, "pid": int(pid.value), "owner_hwnd": owner,
                "visible": bool(api.IsWindowVisible(hwnd)), "class_sha256": hashlib.sha256(name.value.encode()).hexdigest(),
                "class_name": name.value}
    def select():
        groups, failures, total, relevant = {role: [] for role in TARGET_CLASSES}, [], 0, 0
        @callback_type
        def collect(hwnd, _):
            nonlocal total, relevant
            try:
                total += 1
                observation_budget(deadline)
                observer_require("snapshot.window.count", total <= 256)
                name = ctypes.create_unicode_buffer(256)
                count = api.GetClassNameW(hwnd, name, len(name))
                observer_require("snapshot.window.class", 0 < count < 255)
                if name.value not in TARGET_CLASSES.values() or not api.IsWindowVisible(hwnd):
                    return True
                relevant += 1
                observer_require("snapshot.window.count", relevant <= 16)
                row = binding(hwnd)
                image = str(local_image_path(psutil.Process(row["pid"]).exe()))
                role = targeted_role(row["class_name"], image, native)
                if role is not None:
                    row["selection_path"] = image
                    groups[role].append(row)
                return True
            except Exception as exc:
                failures.append(exc)
                return False
        complete = api.EnumDesktopWindows(handle, collect, 0)
        if failures:
            raise failures[0]
        observer_require("snapshot.window.enumerate", bool(complete))
        return groups
    def title(hwnd):
        ctypes.set_last_error(0)
        length = api.GetWindowTextLengthW(hwnd)
        if length < 0 or win32_error():
            raise passive.PassivePredicateFailure("passive.private_title.read")
        if length > 512:
            raise passive.PassivePredicateFailure("passive.private_title.size")
        text = ctypes.create_unicode_buffer(513)
        ctypes.set_last_error(0)
        copied = api.GetWindowTextW(hwnd, text, len(text))
        if win32_error():
            raise passive.PassivePredicateFailure("passive.private_title.read")
        if copied != length or api.GetWindowTextLengthW(hwnd) != length:
            raise passive.PassivePredicateFailure("passive.private_title.changed")
        return {"state": "measured", **passive.bounded_private_text(text.value)}
    try:
        selected = select()
        capture["selection_counts"] = {role: len(rows) for role, rows in selected.items()}
        if len(selected["performance"]) != 1:
            capture.update(target_state="not_reproduced", collection_complete=False)
            return
        capture["target_state"] = "captured"
        signers = {}
        for role, rows in selected.items():
            observation_budget(deadline)
            if len(rows) != 1:
                capture["roots"][role] = {"state": "not_reproduced", "matches": len(rows)}
                continue
            row = rows[0]
            item = capture["roots"][role] = {"state": "incomplete", "binding": row}
            try:
                proof = observed_process(row["pid"], deadline)
                item["process"] = proof
                observer_require("snapshot.window.identity_changed", proof["path"] == row["selection_path"]
                                 and proof["session_id"] == capture["session_id"])
                if row["pid"] not in signers:
                    try:
                        signers[row["pid"]] = passive.microsoft_trust(proof["path"])
                    except Exception as exc:
                        signers[row["pid"]] = {"error": targeted_error(exc)}
                item["signer"] = signers[row["pid"]]
                def require_bound(row=row, proof=proof):
                    current = binding(row["hwnd"])
                    current["selection_path"] = row["selection_path"]
                    observer_require("snapshot.window.identity_changed", current == row)
                    observer_require("snapshot.window.identity_changed", observed_process(row["pid"], deadline) == proof)
                    current = binding(row["hwnd"])
                    current["selection_path"] = row["selection_path"]
                    observer_require("snapshot.window.identity_changed", current == row)
                    return True
                if role == "performance":
                    try:
                        item["parent"] = targeted_parent(row["pid"], proof, deadline)
                    except Exception as exc:
                        item["parent"] = {"state": "unavailable", "error": targeted_error(exc)}
                    try:
                        require_bound()
                        item["private_title"] = title(row["hwnd"])
                    except Exception as exc:
                        item["private_title"] = {"state": "unavailable", "error": targeted_error(exc)}
                require_bound()
                item["metadata"] = passive.native_window(row["hwnd"], deadline=deadline, private_diagnostic=True,
                    private_root_text=role == "performance", private_owner_pid=row["pid"], private_binding_check=require_bound)
                after = binding(row["hwnd"])
                after["selection_path"] = row["selection_path"]
                item["identity_stable"] = after == row and observed_process(row["pid"], deadline) == proof
                if role == "performance" and item["private_title"].get("state") == "measured":
                    require_bound()
                    item["title_stable"] = title(row["hwnd"]) == item["private_title"]
                item["state"] = "captured" if item["identity_stable"] and item.get("title_stable") is not False else "changed"
            except Exception as exc:
                item["error"] = targeted_error(exc)
        after = select()
        capture["selection_readback_counts"] = {role: len(rows) for role, rows in after.items()}
        capture["selection_stable"] = after == selected
        default_desktop(checks)
        capture["desktop_stable"] = context == desktop_context() and native == passive.native_context()
        capture["collection_complete"] = (capture["selection_stable"] and capture["desktop_stable"]
            and all(item.get("state") == "captured" for item in capture["roots"].values())
            and set(capture["roots"]) == set(TARGET_CLASSES))
    except Exception as exc:
        primary = exc
        capture["failure"] = targeted_error(exc)
    finally:
        try:
            infrastructure_check(checks, "desktop.close", lambda: observer_require("snapshot.desktop.close", bool(api.CloseDesktop(handle))))
            capture["desktop_closed"] = True
        except Exception as exc:
            capture["desktop_closed"] = False
            capture["collection_complete"] = False
            if primary is None:
                capture["failure"] = targeted_error(exc)
            else:
                capture["cleanup_failure"] = targeted_error(exc)


def execute_targeted_observer(source):
    capture = {"collection_complete": False, "target_state": "incomplete", "roots": {},
               "product_assets_accessed": False, "product_executed": False, "profile_accessed": False,
               "trust_store_changed": False, "private_key_used": False, "guard_qualified": False}
    checks, deadline = {}, time.monotonic() + 12
    try:
        cloud_dev.check_python()
        cloud_dev.check_locks()
        selfcheck_source(source)
        capture["source_before"] = True
        targeted_native_capture(capture, checks, deadline)
    except Exception as exc:
        capture["failure"] = targeted_error(exc)
    finally:
        try:
            selfcheck_source(source)
            observation_budget(deadline)
            capture["source_after"] = True
        except Exception as exc:
            capture["collection_complete"] = False
            capture["source_after"] = False
            if "failure" not in capture:
                capture["failure"] = targeted_error(exc)
        capture["infrastructure_checks"] = safe_check_states(checks)
    return {"schema": TARGETED_OBSERVATION_SCHEMA, "source": source, "capture": capture}


def validate_targeted_observation(value, source):
    """Reject oversized/foreign output before the private parent receipt accepts it."""
    observer_require("snapshot.json.envelope", isinstance(value, dict)
                     and set(value) == {"schema", "source", "capture"}
                     and value["schema"] == TARGETED_OBSERVATION_SCHEMA and value["source"] == source)
    capture = value["capture"]
    observer_require("snapshot.json.envelope", isinstance(capture, dict) and isinstance(capture.get("roots"), dict)
                     and set(capture) <= {"collection_complete", "target_state", "roots", "context", "session_id",
                         "selection_counts", "selection_readback_counts", "selection_stable", "desktop_stable",
                         "desktop_closed", "failure", "cleanup_failure", "source_before", "source_after",
                         "infrastructure_checks", "product_assets_accessed", "product_executed", "profile_accessed",
                         "trust_store_changed", "private_key_used", "guard_qualified"}
                     and set(capture["roots"]) <= set(TARGET_CLASSES)
                     and type(capture.get("collection_complete")) is bool
                     and capture.get("target_state") in {"incomplete", "captured", "not_reproduced"})
    for key in ("product_assets_accessed", "product_executed", "profile_accessed", "trust_store_changed", "private_key_used", "guard_qualified"):
        observer_require("snapshot.json.envelope", capture.get(key) is False)
    def require(condition):
        observer_require("snapshot.json.envelope", condition)
    def integer(value, low=0, high=2**64):
        return type(value) is int and low <= value < high
    def error(value):
        require(isinstance(value, dict))
        if "kind" in value:
            require({"kind", "hresult"} <= set(value) <= {"kind", "hresult", "predicate", "cleanup"}
                    and value["kind"] == "NativeFailure" and isinstance(value["hresult"], str)
                    and re.fullmatch(r"0x[0-9a-f]{8}", value["hresult"]) is not None
                    and ("predicate" not in value or value["predicate"] in passive.PREDICATES)
                    and ("cleanup" not in value or isinstance(value["cleanup"], list)
                         and 0 < len(value["cleanup"]) <= 16
                         and all(code in passive.PREDICATES for code in value["cleanup"])))
        elif "child_process" in value:
            require(set(value) == {"diagnostic_code", "child_process"}
                    and value["diagnostic_code"] in CHILD_CODES and isinstance(value["child_process"], dict))
            require(HistoricalChildFailure(value["diagnostic_code"], value["child_process"]).receipt == value)
        else:
            require(bool(value) and public_failure_summary(value) == value)
    def process(value):
        require(isinstance(value, dict) and set(value) == {"pid", "created", "path", "sha256", "session_id"}
                and integer(value["pid"], 1, 2**32) and integer(value["session_id"], 0, 2**32)
                and type(value["created"]) in (int, float) and math.isfinite(value["created"]) and value["created"] > 0
                and isinstance(value["path"], str) and 0 < len(value["path"]) <= 1024
                and PureWindowsPath(value["path"]).is_absolute() and all(ord(c) >= 32 for c in value["path"])
                and isinstance(value["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None)
    def text(value, *, name):
        require(isinstance(value, dict) and value.get("state") in {"measured", "unsupported", "unavailable", "not_read"})
        numeric = {"variant_tag", "read_hresult", "check_hresult", "check_bool", "clear_hresult", "bstr_units"}
        allowed = {"state", "error", "reason", "text", "utf16_units", "utf8_bytes"} | (numeric if name else set())
        require(set(value) <= allowed)
        if value["state"] == "measured":
            expected = passive.bounded_private_text(value.get("text"))
            require(all(type(value.get(k)) is type(v) and value.get(k) == v for k, v in expected.items()))
            if name:
                require(numeric <= set(value) and value["variant_tag"] == 8 and value["check_bool"] == 0
                        and value["bstr_units"] == value["utf16_units"]
                        and all(integer(value[k], 0, 2**31) for k in ("read_hresult", "check_hresult", "clear_hresult")))
            require("error" not in value and "reason" not in value)
        elif value["state"] == "unsupported":
            require(name and passive.canonical_unsupported_name(value))
        else:
            require(not {"text", "utf16_units", "utf8_bytes"} & set(value))
            if value["state"] == "not_read":
                require(value.get("reason") in {"unbound_root", "changed_binding", "foreign_or_unknown_owner"}
                        and not numeric & set(value))
            else:
                require("error" in value)
        if "error" in value:
            error(value["error"])
        for key in numeric & set(value):
            low, high = (0, 2**16) if key == "variant_tag" else (0, 2**32) if key == "bstr_units" else (-(2**31), 2**31)
            require(value[key] is None or integer(value[key], low, high))
    if "context" in capture:
        passive.validate_evidence({"context": capture["context"], "windows": {}, "signers": {}}, {}, {})
    if "session_id" in capture:
        require(integer(capture["session_id"], 0, 2**32))
    for key in ("source_before", "source_after", "selection_stable", "desktop_stable", "desktop_closed"):
        if key in capture:
            require(type(capture[key]) is bool)
    for key in ("selection_counts", "selection_readback_counts"):
        if key in capture:
            require(isinstance(capture[key], dict) and set(capture[key]) == set(TARGET_CLASSES)
                    and all(integer(v, 0, 17) for v in capture[key].values()) and sum(capture[key].values()) <= 16)
    for key in ("failure", "cleanup_failure"):
        if key in capture:
            error(capture[key])
    if "infrastructure_checks" in capture:
        require(valid_check_states(capture["infrastructure_checks"]))
    fact_keys = {"variant_tag", "read_hresult", "check_hresult", "check_bool", "not_supported", "type_matches",
                 "bool_valid", "typed_value", "clear_hresult", "semantic"}
    def facts(rows):
        require(isinstance(rows, dict) and set(rows) == set(passive.PROPERTIES))
        for key, row in rows.items():
            require(isinstance(row, dict) and set(row) == fact_keys)
            require(row["variant_tag"] is None or integer(row["variant_tag"], 0, 2**16))
            for field in ("read_hresult", "check_hresult", "check_bool", "clear_hresult"):
                require(row[field] is None or integer(row[field], -(2**31), 2**31))
            require(type(row["type_matches"]) is bool)
            for field in ("not_supported", "bool_valid"):
                require(row[field] is None or type(row[field]) is bool)
            kind = passive.PROPERTIES[key][1]
            require(row["typed_value"] is None or (integer(row["typed_value"], -(2**31), 2**31) if kind is int
                                                       else type(row["typed_value"]) is bool))
            require(key not in {"pid", "native_hwnd"} or row["typed_value"] is None)
            require(row["semantic"] in {"unread", "wrong-type", "check-failed", "unsupported", "typed", "read-failed"})
    for role, item in capture["roots"].items():
        observer_require("snapshot.json.envelope", isinstance(item, dict)
            and set(item) <= {"state", "matches", "binding", "process", "signer", "parent", "private_title",
                             "metadata", "identity_stable", "title_stable", "error"}
            and item.get("state") in {"captured", "incomplete", "changed", "not_reproduced"})
        if "binding" not in item:
            observer_require("snapshot.json.envelope", item["state"] == "not_reproduced")
            continue
        for key in ("identity_stable", "title_stable"):
            if key in item:
                require(type(item[key]) is bool)
        if "error" in item:
            error(item["error"])
        if "process" in item:
            process(item["process"])
        if "private_title" in item:
            text(item["private_title"], name=False)
        if "parent" in item:
            parent = item["parent"]
            require(isinstance(parent, dict) and set(parent) <= {"state", "depth", "pid", "reason", "process", "signer",
                    "child_readback", "parent_readback", "parent_pid_readback", "stable", "error"}
                    and parent.get("state") in {"unavailable", "measured", "changed"})
            if "depth" in parent:
                require(type(parent["depth"]) is int and parent["depth"] == 1)
            for key in ("pid", "parent_pid_readback"):
                if key in parent:
                    require(integer(parent[key], 0, 2**32))
            for key in ("process", "child_readback", "parent_readback"):
                if key in parent:
                    process(parent[key])
            if "error" in parent:
                error(parent["error"])
            if "reason" in parent:
                require(parent["reason"] == "no_parent")
            if "stable" in parent:
                require(type(parent["stable"]) is bool)
            if "signer" in parent:
                require("process" in parent and "context" in capture)
                passive.validate_evidence({"context": capture["context"], "windows": {},
                    "signers": {str(parent["process"]["pid"]): parent["signer"]}}, {},
                    {str(parent["process"]["pid"]): parent["process"]})
            if parent["state"] in {"measured", "changed"}:
                require({"depth", "pid", "process", "signer", "child_readback", "parent_readback", "parent_pid_readback", "stable"} <= set(parent))
                stable = (parent["child_readback"] == item["process"] and parent["process"] == parent["parent_readback"]
                          and parent["process"]["created"] <= item["process"]["created"]
                          and parent["pid"] == parent["parent_pid_readback"] == parent["process"]["pid"])
                require(parent["stable"] == stable and (parent["state"] == "measured") == stable)
        binding = item["binding"]
        require(isinstance(binding, dict))
        observer_require("snapshot.json.envelope", set(binding) == {"hwnd", "pid", "tid", "owner_hwnd", "visible",
                         "class_sha256", "class_name", "selection_path"}
                         and binding["class_name"] == TARGET_CLASSES[role]
                         and binding["class_sha256"] == hashlib.sha256(binding["class_name"].encode()).hexdigest())
        require(all(integer(binding[k], 1, 2**32) for k in ("pid", "tid"))
                and integer(binding["hwnd"], 1) and integer(binding["owner_hwnd"]) and binding["visible"] is True
                and isinstance(binding["selection_path"], str) and 0 < len(binding["selection_path"]) <= 1024)
        if item["state"] == "captured":
            require(item.get("identity_stable") is True and item.get("title_stable") is not False
                    and {"process", "signer", "metadata"} <= set(item))
        if role != "performance":
            observer_require("snapshot.json.envelope", "private_title" not in item and "parent" not in item)
        if "metadata" in item:
            metadata = dict(item["metadata"])
            if "uia" in metadata:
                uia = dict(metadata["uia"])
                if "variant_facts" in uia:
                    facts(uia.pop("variant_facts"))
                if "private_name" in uia:
                    observer_require("snapshot.json.envelope", role == "performance")
                    text(uia.pop("private_name"), name=True)
                if "descendant_witness" in uia:
                    witness = uia.pop("descendant_witness")
                    observer_require("snapshot.json.envelope", role != "performance" and isinstance(witness, dict)
                        and set(witness) <= {"state", "nodes", "depth", "accepted_nodes", "conditions", "properties",
                                             "property_errors", "variant_facts", "private_name", "error"}
                        and witness.get("state") in {"complete", "rejected", "unavailable"})
                    if witness["state"] == "rejected":
                        observer_require("snapshot.json.envelope", set(witness["properties"]) == set(passive.PROPERTIES))
                        facts(witness["variant_facts"])
                        require(integer(witness.get("depth"), 1, 9) and integer(witness.get("accepted_nodes"), 0, 128))
                        child = witness["properties"]
                        require(all(child[k] is None or type(child[k]) is kind for k, (_, kind) in passive.PROPERTIES.items()))
                        errors = witness.get("property_errors")
                        require(isinstance(errors, dict) and set(errors) <= set(passive.PROPERTIES)
                                and all(child[k] is None for k in errors))
                        for entry in errors.values():
                            error(entry)
                        require(witness.get("conditions") == passive.descendant_rejection_facts(
                            {**child, "property_errors": errors}, uia.get("pid"))
                            and all(type(v) is bool for v in witness["conditions"].values()))
                    if "private_name" in witness:
                        require(witness["state"] == "rejected")
                        text(witness["private_name"], name=True)
                    if "error" in witness:
                        error(witness["error"])
                    if witness["state"] == "complete":
                        require(set(witness) == {"state", "nodes"} and integer(witness["nodes"], 0, 129))
                    if witness["state"] == "unavailable":
                        require(set(witness) == {"state", "error"})
                metadata["uia"] = uia
            owner_process = item["process"]
            observer_require("snapshot.json.envelope", targeted_role(binding["class_name"], owner_process["path"], capture["context"]) == role
                             and owner_process["pid"] == binding["pid"])
            passive.validate_evidence({"context": capture["context"], "windows": {str(binding["hwnd"]): metadata},
                                      "signers": {str(owner_process["pid"]): item["signer"]}},
                                     {str(binding["hwnd"]): binding}, {str(owner_process["pid"]): owner_process})
    if capture["collection_complete"]:
        require(capture["target_state"] == "captured" and set(capture["roots"]) == set(TARGET_CLASSES)
                and all(item["state"] == "captured" and item.get("identity_stable") is True for item in capture["roots"].values())
                and all(capture.get(k) is True for k in ("source_before", "source_after", "selection_stable", "desktop_stable", "desktop_closed"))
                and capture.get("selection_counts") == capture.get("selection_readback_counts") == dict.fromkeys(TARGET_CLASSES, 1)
                and capture.get("infrastructure_checks", {}).get("desktop.close", {}).get("state") == "complete"
                and "failure" not in capture and "cleanup_failure" not in capture)
    # There are exactly two approved text kinds, each with both bounds and explicit success/failure.
    def walk(node):
        if isinstance(node, dict):
            if "text" in node:
                text = passive.bounded_private_text(node["text"])
                observer_require("snapshot.json.envelope", node.get("state") == "measured"
                                 and all(node.get(k) == v for k, v in text.items()))
            for key, item in node.items():
                observer_require("snapshot.json.envelope", isinstance(key, str) and len(key) <= 128)
                walk(item)
        elif isinstance(node, list):
            observer_require("snapshot.json.envelope", len(node) <= 128)
            for item in node:
                walk(item)
        elif isinstance(node, str):
            observer_require("snapshot.json.envelope", len(node) <= 2048)
        else:
            observer_require("snapshot.json.envelope", node is None or type(node) in (bool, int)
                             or type(node) is float and math.isfinite(node))
    walk(capture)
    observer_require("snapshot.json.envelope", len(json.dumps(value).encode()) <= 256 * 1024)
    return capture


def targeted_window_diagnostic(source, output):
    cloud_dev.check_python()
    cloud_dev.check_locks()
    selfcheck_source(source)
    destination = cloud_dev.fresh_output(output)
    result = {"schema": "costflow.targeted_windows_diagnostic.v1", "source": source,
              "collection_complete": False, "failure": None, "release_qualified": False,
              "product_assets_accessed": False, "product_executed": False, "profile_accessed": False,
              "trust_store_changed": False, "private_key_used": False, "guard_qualified": False}
    try:
        value = run_json(*observation_command(source, targeted=True), role="observation", timeout=15)
        runtime = value.pop("observer_runtime")
        result["capture"] = validate_targeted_observation(value, source)
        result["observer_runtime"] = runtime
        result["collection_complete"] = result["capture"]["collection_complete"]
    except Exception as exc:
        result["failure"] = targeted_error(exc)
    finally:
        try:
            selfcheck_source(source)
            result["source_after"] = True
        except Exception as exc:
            result["source_after"] = False
            result["collection_complete"] = False
            if result["failure"] is None:
                result["failure"] = targeted_error(exc)
        encoded = (json.dumps(result, sort_keys=True) + "\n").encode()
        if len(encoded) > MAX_RECEIPT:
            raise RuntimeError("Targeted receipt exceeds private cap")
        receipt = destination / "receipt.json"
        receipt.write_bytes(encoded)
        receipt.chmod(0o600)
    return result


def window_snapshot_diagnostic(source: dict, output: str) -> dict:
    """Read-only preinstall snapshot/classification; no product assets or execution."""
    cloud_dev.check_python()
    cloud_dev.check_locks()
    selfcheck_source(source)
    destination = cloud_dev.fresh_output(output)
    checks = {}
    result = {"schema": "costflow.windows_snapshot_diagnostic.v1", "source": source,
              "passed": False, "failure": None, "infrastructure_checks": checks,
              "window_observation_attempted": False, "window_observation_executed": False, "product_assets_accessed": False,
              "product_executed": False, "profile_accessed": False,
              "trust_store_changed": False, "private_key_used": False, "release_qualified": False,
              "caps": {"source_command_seconds": 3, "worker_parent_seconds": 15,
                       "owned_reap_seconds": 5, "snapshot_pairs": 2}}
    try:
        result["window_observation_attempted"] = True
        baseline = observe_windows(checks, source)
        result["window_observation_executed"] = True
        result["baseline"] = baseline
        current = observe_windows(checks, source)
        result["current"] = current
        # With no tracked owners, guard.new_owner blocks any non-infrastructure visible HWND.
        # The owned interpreter sentinel is never an allowed product and is never executed here.
        guard_window_scope(current, baseline, "silent-install", {}, Path(sys.executable), "0" * 64, checks)
        result["passed"] = True
    except InfrastructureFailure as exc:
        result["failure"] = exc.receipt
    finally:
        try:
            infrastructure_check(checks, "source.after", lambda: selfcheck_source(source))
        except InfrastructureFailure as exc:
            result["passed"] = False
            result["failure"] = result["failure"] or exc.receipt
        encoded = (json.dumps(result, sort_keys=True) + "\n").encode()
        if len(encoded) > MAX_RECEIPT:
            raise RuntimeError("Window snapshot receipt exceeds 1MiB")
        (destination / "receipt.json").write_bytes(encoded)
    return result


def local_process_session(pid: int) -> int:
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.ProcessIdToSessionId.restype = wintypes.BOOL
    value = wintypes.DWORD()
    if not api.ProcessIdToSessionId(pid, ctypes.byref(value)):
        raise OSError(win32_error(), "Process session unavailable")
    return int(value.value)


def local_session_active(session: int) -> bool:
    """Local WTSConnectState only; free the returned buffer even on error."""
    from ctypes import wintypes

    api = observer_call("snapshot.session.api", lambda: ctypes.WinDLL("wtsapi32", use_last_error=True))
    api.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                               ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    api.WTSQuerySessionInformationW.restype = wintypes.BOOL
    api.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    api.WTSFreeMemory.restype = None
    buffer, size, primary = ctypes.c_void_p(), wintypes.DWORD(), None
    try:
        ok = observer_call("snapshot.session.query", lambda: api.WTSQuerySessionInformationW(None, session, 8, ctypes.byref(buffer), ctypes.byref(size)))
        observer_require("snapshot.session.query", bool(ok))
        observer_require("snapshot.session.buffer", bool(buffer.value))
        observer_require("snapshot.session.size", size.value == ctypes.sizeof(ctypes.c_int))
        state = observer_call("snapshot.session.state", lambda: ctypes.cast(buffer, ctypes.POINTER(ctypes.c_int)).contents.value)
        observer_require("snapshot.session.state", type(state) is int and 0 <= state <= 9)
        return state == 0  # WTSActive only; every other valid state still blocks.
    except Exception as exc:
        primary = exc
        raise
    finally:
        if buffer.value:
            try:
                observer_call("snapshot.session.free", lambda: api.WTSFreeMemory(buffer))
            except ObserverPrimitiveFailure:
                if primary is None:
                    raise
                record_observer_cleanup(primary, "snapshot.session.free")


def observation_budget(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise InfrastructureFailure("guard.budget", {"timed_out": True, "timeout_seconds": 12})


def require_image_stamp(left, right, stage: str, *, same_handle: bool = False) -> None:
    """Compare like semantics; Windows path ctime is birth, handle ctime is change.

    Pinned CPython 3.13.7 path stat overwrites ctime with birthtime, whereas
    fstat retains ChangeTime. Cross-API comparison binds birthtime; the original
    handle's ChangeTime must still be stable across hashing. No field is omitted
    on missing/malformed data, and only fixed field identifiers escape.
    """
    windows = sys.platform == "win32"
    if windows:
        observer_require("image.stamp_runtime", sys.implementation.name == "cpython"
                         and sys.version_info[:3] == (3, 13, 7))
    fields = [("dev", "st_dev"), ("ino", "st_ino"), ("size", "st_size"), ("mtime", "st_mtime_ns")]
    if windows:
        fields.append(("birthtime", "st_birthtime_ns"))
    if same_handle or not windows:
        fields.append(("ctime", "st_ctime_ns"))
    for field, attribute in fields:
        code = f"{stage}.{field}"
        a = observer_call(code, lambda attribute=attribute: getattr(left, attribute))
        b = observer_call(code, lambda attribute=attribute: getattr(right, attribute))
        observer_require(code, type(a) is int and type(b) is int and a == b)
    if windows and not same_handle:
        code = f"{stage}.ctime"
        change = observer_call(code, lambda: left.st_ctime_ns)
        creation = observer_call(code, lambda: right.st_ctime_ns)
        # Fail closed if this runtime's path stat no longer has the pinned semantics.
        observer_require(code, type(change) is int and type(creation) is int
                         and creation == right.st_birthtime_ns)


def observed_process(pid: int, deadline: float) -> dict:
    """Fresh objects and stable file stamps reject PID reuse and image replacement."""
    psutil = observer_call("process.dependencies", lambda: __import__("psutil"))

    def identity():
        observer_call("process.budget", lambda: observation_budget(deadline))
        process = observer_call("process.inspect", lambda: psutil.Process(pid))
        created = observer_call("process.birth_read", process.create_time)
        image = local_image_path(observer_call("process.path_read", process.exe))
        observer_require("process.birth", math.isfinite(created) and created > 0)
        observer_require("process.path_length", len(str(image)) <= 1024)
        return created, image, observer_call("process.session", lambda: local_process_session(pid))

    before = identity()
    image = before[1]
    with observer_call("image.open", lambda: image.open("rb")) as stream:
        start = observer_call("image.stat_before", lambda: os.fstat(stream.fileno()))
        size = observer_call("image.stable_before.size", lambda: start.st_size)
        observer_require("image.stable_before.size", type(size) is int)
        observer_require("image.size", 0 < size <= 256 * 1024 * 1024)
        require_image_stamp(start, observer_call("image.path_stat_before", image.stat), "image.stable_before")
        sha = hashlib.sha256()
        while chunk := observer_call("image.read", lambda: stream.read(1024 * 1024)):
            observer_call("process.budget", lambda: observation_budget(deadline))
            sha.update(chunk)
        end = observer_call("image.stat_after", lambda: os.fstat(stream.fileno()))
        path_end = observer_call("image.path_stat_after", image.stat)
        require_image_stamp(start, end, "image.handle_stable", same_handle=True)
        require_image_stamp(end, path_end, "image.stable_after")
    after = observer_call("process.identity_readback", identity)
    observer_require("process.identity_changed", after == before)
    return {"pid": pid, "created": before[0], "path": str(image), "sha256": sha.hexdigest(), "session_id": before[2]}


def verify_observer_argv(command, args, metadata):
    observer_require("worker.argv_length", len(command) == len(args))
    metadata.update(argv_executable_literal_equal=command[0] == args[0])
    def equal_path(actual, expected):
        if sys.platform != "win32":
            return actual == expected
        # Same strict local/nonreparse filesystem method as the existing DPAPI path checks.
        return (local_image_path(actual).resolve(strict=True) == local_image_path(expected).resolve(strict=True))
    metadata["argv0_path_same"] = observer_call("worker.argv_path", lambda: equal_path(command[0], args[0]))
    observer_require("worker.argv_executable", metadata["argv0_path_same"])
    paths = {6, 7} if len(args) == 13 else set()
    metadata["argv_tail_same"] = all(observer_call("worker.argv_path", lambda i=i: equal_path(command[i], args[i]))
                                     if i in paths else command[i] == args[i] for i in range(1, len(args)))
    observer_require("worker.argv_arguments", metadata["argv_tail_same"])


NAME_SCAN_CATEGORIES = {"enumeration", "ordinary", "windows-idle-placeholder", "windows-system-placeholder"}
BIRTH_VALUE_KINDS = {"unread", "wrong-type", "nonfinite", "unrepresentable", "finite-zero", "finite-positive", "finite-negative"}


def valid_name_scan(value):
    """Only fixed categories/validity cross the boundary, never PID/name/time."""
    return (isinstance(value, dict) and set(value) == {"pid_category", "birth_value", "readback_value",
                                                      "name_valid", "readback_name_matches", "placeholder_name_matches"}
            and isinstance(value["pid_category"], str) and value["pid_category"] in NAME_SCAN_CATEGORIES
            and all(isinstance(value[key], str) and value[key] in BIRTH_VALUE_KINDS
                    for key in ("birth_value", "readback_value"))
            and all(value[key] is None or type(value[key]) is bool
                    for key in ("name_valid", "readback_name_matches", "placeholder_name_matches")))


def birth_value_kind(value):
    if type(value) not in (int, float):
        return "wrong-type"
    try:
        if not math.isfinite(value):
            return "nonfinite"
    except OverflowError:
        return "unrepresentable"
    return "finite-zero" if value == 0 else "finite-positive" if value > 0 else "finite-negative"


def scan_birth(value, category, facts, *, readback=False):
    prefix = "snapshot.names.birth_readback" if readback else "snapshot.names.birth"
    kind = birth_value_kind(value)
    facts["readback_value" if readback else "birth_value"] = kind
    observer_require(prefix + "_type", kind != "wrong-type")
    observer_require(prefix + "_finite", kind in {"finite-zero", "finite-positive", "finite-negative"})
    if category == "ordinary":
        observer_require(prefix + "_positive", kind == "finite-positive")
        return ("ordinary-process-time", value)
    # psutil7.2.2's PID0 fallback deliberately returns0. PID4 may use
    # either a native positive time or the documented0 fallback. These
    # are fixed system placeholders, never ordinary user-process identities.
    allowed = {"finite-zero"} if category == "windows-idle-placeholder" else {"finite-zero", "finite-positive"}
    observer_require(prefix + "_sentinel", kind in allowed)
    return (category, "system-placeholder-zero") if kind == "finite-zero" else (category, value)


def security_process_names(psutil, deadline, *, owner_pids=None):
    security = {role: [] for role in sorted(SECURITY_PROCESSES)}
    facts = {"pid_category": "enumeration", "birth_value": "unread", "readback_value": "unread",
             "name_valid": None, "readback_name_matches": None, "placeholder_name_matches": None}
    try:
        pids = (observer_call("snapshot.names.enumerate", psutil.pids) if owner_pids is None else sorted(owner_pids))
        observer_require("snapshot.names.shape", isinstance(pids, list))
        seen = set()
        for pid in pids:
            facts = {"pid_category": "enumeration", "birth_value": "unread", "readback_value": "unread",
                     "name_valid": None, "readback_name_matches": None, "placeholder_name_matches": None}
            observation_budget(deadline)
            observer_require("snapshot.names.pid", type(pid) is int and 0 <= pid < 2**32)
            placeholder = sys.platform == "win32" and pid in (0, 4)
            category = ("windows-idle-placeholder" if pid == 0 else "windows-system-placeholder") if placeholder else "ordinary"
            facts = {"pid_category": category, "birth_value": "unread", "readback_value": "unread",
                     "name_valid": None, "readback_name_matches": None, "placeholder_name_matches": None}
            observer_require("snapshot.names.duplicate", pid not in seen)
            seen.add(pid)
            if placeholder:
                observer_require("snapshot.names.placeholder_runtime", getattr(psutil, "__version__", None) == "7.2.2")
            process = observer_call("snapshot.names.process", lambda pid=pid: psutil.Process(pid))
            birth = observer_call("snapshot.names.birth_read", process.create_time)
            identity = scan_birth(birth, category, facts)
            name = observer_call("snapshot.names.read", process.name)
            facts["name_valid"] = isinstance(name, str) and 0 < len(name) <= 256
            observer_require("snapshot.names.type", facts["name_valid"])
            if placeholder:
                expected = "System Idle Process" if pid == 0 else "System"
                facts["placeholder_name_matches"] = name == expected
                observer_require("snapshot.names.placeholder_name", facts["placeholder_name_matches"])
            # Fresh readbacks retain ordinary PID-reuse and name-change detection.
            # Denial/disappearance on either placeholder or ordinary reads blocks;
            # no process is omitted from the complete scan.
            after_process = observer_call("snapshot.names.process", lambda pid=pid: psutil.Process(pid))
            after = observer_call("snapshot.names.birth_readback_read", after_process.create_time)
            after_identity = scan_birth(after, category, facts, readback=True)
            observer_require("snapshot.names.identity_changed", after_identity == identity)
            after_name = observer_call("snapshot.names.name_readback", after_process.name)
            observer_require("snapshot.names.name_readback_type", isinstance(after_name, str) and 0 < len(after_name) <= 256)
            facts["readback_name_matches"] = after_name == name
            observer_require("snapshot.names.name_changed", facts["readback_name_matches"])
            if placeholder:
                observer_require("snapshot.names.placeholder_name_readback", after_name == expected)
            if name.casefold() in security:
                security[name.casefold()].append(pid)
        facts = {"pid_category": "enumeration", "birth_value": "unread", "readback_value": "unread",
                 "name_valid": None, "readback_name_matches": None, "placeholder_name_matches": None}
        after_pids = (observer_call("snapshot.names.enumerate", psutil.pids) if owner_pids is None else sorted(owner_pids))
        observer_require("snapshot.names.enumeration_stable", isinstance(after_pids, list)
                         and all(type(pid) is int and 0 <= pid < 2**32 for pid in after_pids)
                         and len(after_pids) == len(seen) and set(after_pids) == seen)
        return security
    except ObserverPrimitiveFailure as exc:
        exc.receipt["name_scan"] = facts
        raise


def non_target_inventory(psutil, owner_pids, deadline):
    """Aggregate zero-HWND observations, never approve their image or warning absence."""
    before = observer_call("snapshot.names.enumerate", psutil.pids)
    observer_require("snapshot.names.shape", isinstance(before, list) and len(before) <= 512)
    observer_require("snapshot.names.pid", all(type(pid) is int and 0 <= pid < 2**32 for pid in before))
    observer_require("snapshot.names.duplicate", len(before) == len(set(before)))
    observer_require("snapshot.names.enumeration_stable", set(owner_pids) <= set(before))
    names, unreadable = {role: 0 for role in sorted(SECURITY_PROCESSES)}, 0
    for pid in set(before) - set(owner_pids):
        observation_budget(deadline)
        try:
            name = psutil.Process(pid).name()
            if not isinstance(name, str) or not 0 < len(name) <= 256:
                unreadable += 1
            elif name.casefold() in names:
                names[name.casefold()] += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            unreadable += 1
        except Exception as exc:
            raise ObserverPrimitiveFailure("snapshot.inventory.name", exc) from None
    after = observer_call("snapshot.names.enumerate", psutil.pids)
    observer_require("snapshot.names.shape", isinstance(after, list) and len(after) <= 512)
    observer_require("snapshot.names.pid", all(type(pid) is int and 0 <= pid < 2**32 for pid in after))
    observer_require("snapshot.names.duplicate", len(after) == len(set(after)))
    observer_require("snapshot.names.enumeration_stable", set(owner_pids) <= set(after))
    return {"scope": "no-enumerated-default-root-non-target", "observed": len(set(before) - set(owner_pids)),
            "unqualified": len(set(before) - set(owner_pids)), "unreadable_name": unreadable,
            "added": len(set(after) - set(before)), "removed": len(set(before) - set(after)),
            "named_security_counts": names, "warning_absence_qualified": False}


def validate_non_target_inventory(value):
    fields = {"scope", "observed", "unqualified", "unreadable_name", "added", "removed",
              "named_security_counts", "warning_absence_qualified"}
    valid = (isinstance(value, dict) and set(value) == fields and value["scope"] == "no-enumerated-default-root-non-target"
             and value["warning_absence_qualified"] is False
             and all(type(value[k]) is int and 0 <= value[k] <= 512 for k in
                     ("observed", "unqualified", "unreadable_name", "added", "removed"))
             and value["unqualified"] == value["observed"] and value["unreadable_name"] <= value["observed"]
             and isinstance(value["named_security_counts"], dict)
             and set(value["named_security_counts"]) == SECURITY_PROCESSES
             and all(type(v) is int and 0 <= v <= value["observed"] for v in value["named_security_counts"].values())
             and sum(value["named_security_counts"].values()) <= value["observed"])
    observer_require("snapshot.inventory.schema", valid)


def passive_operation_projection(evidence):
    """Keep raw focus facts private; compare the safety facts for no-global-input scopes."""
    import copy
    result = copy.deepcopy(evidence)
    for metadata in result.get("windows", {}).values():
        uia = metadata.get("uia", {})
        body = uia.get("body", {})
        if body.get("input_policy") != "no-global-input" or body.get("complete") is not True:
            continue
        uia.pop("keyboard_focus", None)
        for row in body.get("rows", []):
            row["properties"].pop("keyboard_focus", None)
        # Raw traversal hash includes actual focus. Complete validated body rows retain every other fact.
        uia.get("descendant_scan", {}).pop("sha256", None)
    return result


def direct_baseline_projection(snapshot):
    """Compare applicability, not changing telemetry of positively bound finite OS roots.

    Each capture is independently validated and classified. This comparison copy
    never changes the raw capture, completes unknown coverage, or exempts a target.
    """
    passive.validate_evidence(snapshot["passive"], snapshot["windows"], snapshot["processes"])
    result = passive_operation_projection(snapshot["passive"])
    for key, window in snapshot["windows"].items():
        if not window["visible"]:
            continue
        role = passive.background_role(snapshot, snapshot, window, operation_scope="silent-install")
        if role not in {"desktop", "taskbar", "preexisting-runner-terminal"}:
            continue
        metadata = result["windows"][key]
        uia = metadata["uia"]
        if any(row["properties"].get("window_pattern") is True for row in uia.get("body", {}).get("rows", [])):
            raise ObserverPrimitiveFailure("snapshot.guard.untracked")
        private_name = uia.get("private_name", {})
        if private_name.get("state") == "measured" and passive.warning_text(private_name["text"]):
            raise ObserverPrimitiveFailure("snapshot.guard.untracked")
        metadata.pop("foreground", None)
        metadata["uia"] = {"applicable_baseline_role": role, **{field: uia.get(field) for field in
            ("control_type_id", "native_hwnd", "pid")}}
    return result


def operation_snapshot(snapshot, *, direct_baseline=False):
    if type(direct_baseline) is not bool:
        raise ValueError("Explicit direct baseline mode required")
    result = {key: value for key, value in snapshot.items() if key != "non_target_inventory"}
    if "passive" in result:
        result["passive"] = direct_baseline_projection(snapshot) if direct_baseline else passive_operation_projection(result["passive"])
    return result


def native_window_observation(checks: dict, deadline: float, *, direct_baseline=False, failure_context=None) -> dict:
    """Read top-level owners and bounded bound OS baseline UIA bodies; never send input."""
    if type(direct_baseline) is not bool:
        raise ValueError("Explicit direct baseline mode required")
    if failure_context is not None:
        if not direct_baseline or type(failure_context) is not dict:
            raise ValueError("Direct private failure context required")
        failure_context.update(scope="native-passive", samples=[], comparison=None)
    from ctypes import wintypes

    import psutil

    default_desktop(checks)
    api = observer_call("snapshot.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
    context = observer_call("snapshot.context.query", lambda: desktop_context(api))
    valid = (context.get("session_query_succeeded") is True and type(context.get("session_id")) is int
             and context["session_id"] > 0 and all(context.get(k) is True for k in
             ("station_available", "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default")))
    require_infrastructure(checks, "guard.session", valid, **context)
    active = infrastructure_check(checks, "guard.session", lambda: local_session_active(context["session_id"]))
    require_infrastructure(checks, "guard.session", active is True, session_active=active is True,
                           session_id=context["session_id"])
    # default_desktop above sets these prototypes on its own DLL object; repeat here.
    api.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenInputDesktop.restype = wintypes.HANDLE
    api.CloseDesktop.argtypes = [wintypes.HANDLE]
    api.CloseDesktop.restype = wintypes.BOOL
    api.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.GetUserObjectInformationW.restype = wintypes.BOOL
    api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    api.GetWindowThreadProcessId.restype = wintypes.DWORD
    api.IsWindow.argtypes = [wintypes.HWND]
    api.IsWindow.restype = wintypes.BOOL
    api.IsWindowVisible.argtypes = [wintypes.HWND]
    api.IsWindowVisible.restype = wintypes.BOOL
    api.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    api.GetClassNameW.restype = ctypes.c_int
    api.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetWindow.restype = wintypes.HWND
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    api.EnumDesktopWindows.argtypes = [wintypes.HANDLE, callback_type, wintypes.LPARAM]
    api.EnumDesktopWindows.restype = wintypes.BOOL
    handle = observer_call("snapshot.desktop.open", lambda: api.OpenInputDesktop(0, False, 1))
    require_infrastructure(checks, "desktop.open", bool(handle), handle_available=bool(handle))
    primary = None
    try:
        name, needed = ctypes.create_unicode_buffer(256), wintypes.DWORD()
        ok = observer_call("snapshot.desktop.name", lambda: api.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed)))
        require_infrastructure(checks, "desktop.name", bool(ok and name.value == "Default"),
                               name_query_succeeded=bool(ok), name_is_default=name.value == "Default")

        def windows():
            rows, failures = {}, []

            @callback_type
            def collect(hwnd, _):
                try:
                    observation_budget(deadline)
                    observer_require("snapshot.window.count", len(rows) < 256)
                    observer_require("snapshot.window.duplicate", int(hwnd) not in rows)
                    observer_require("snapshot.window.alive", bool(observer_call("snapshot.window.alive", lambda: api.IsWindow(hwnd))))
                    pid, classname = wintypes.DWORD(), ctypes.create_unicode_buffer(256)
                    tid = int(observer_call("snapshot.window.thread", lambda: api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))))
                    count = observer_call("snapshot.window.class", lambda: api.GetClassNameW(hwnd, classname, len(classname)))
                    observer_require("snapshot.window.thread", bool(tid))
                    observer_require("snapshot.window.pid", bool(pid.value))
                    observer_require("snapshot.window.class", type(count) is int and 0 < count < 255)
                    getattr(ctypes, "set_last_error", lambda _: None)(0)
                    owner = int(observer_call("snapshot.window.owner", lambda: api.GetWindow(hwnd, 4)) or 0)  # GW_OWNER; zero is a legitimate no-owner result.
                    if not owner and win32_error():
                        raise ObserverPrimitiveFailure("snapshot.window.owner", OSError(win32_error(), "Window owner unavailable"))
                    row = {"hwnd": int(hwnd), "tid": tid, "pid": int(pid.value),
                           "visible": bool(observer_call("snapshot.window.alive", lambda: api.IsWindowVisible(hwnd))), "owner_hwnd": owner,
                           "class_sha256": hashlib.sha256(classname.value.encode("utf-8")).hexdigest()}
                    after = wintypes.DWORD()
                    observer_require("snapshot.window.identity_changed", bool(observer_call("snapshot.window.identity_readback", lambda: api.IsWindow(hwnd))))
                    after_tid = observer_call("snapshot.window.identity_readback", lambda: api.GetWindowThreadProcessId(hwnd, ctypes.byref(after)))
                    observer_require("snapshot.window.identity_changed", after_tid == tid and after.value == pid.value)
                    rows[int(hwnd)] = row
                    return True
                except Exception as exc:
                    failures.append(exc if isinstance(exc, (InfrastructureFailure, ObserverPrimitiveFailure)) else ObserverPrimitiveFailure("snapshot.unclassified", exc))
                    return False

            complete = bool(observer_call("snapshot.window.enumerate", lambda: api.EnumDesktopWindows(handle, collect, 0)))
            if failures:
                raise failures[0]
            if not complete:
                raise ObserverPrimitiveFailure("snapshot.window.enumerate", OSError(win32_error(), "Input desktop enumeration failed"))
            return rows

        before = infrastructure_check(checks, "guard.window_identity", windows)
        security = infrastructure_check(checks, "guard.scan", lambda: security_process_names(psutil, deadline, owner_pids={r["pid"] for r in before.values()}))
        for pids in security.values():
            pids.sort()
        require_infrastructure(checks, "guard.scan", sum(map(len, security.values())) <= 16,
                               security_count=sum(map(len, security.values())))
        pids = {r["pid"] for r in before.values()} | {pid for group in security.values() for pid in group}
        require_infrastructure(checks, "guard.identity", len(pids) <= 32, process_count=len(pids))
        processes = {str(pid): infrastructure_check(checks, "guard.identity", lambda pid=pid: observed_process(pid, deadline))
                     for pid in sorted(pids)}
        for role, pids in security.items():
            require_infrastructure(checks, "guard.identity", all(Path(processes[str(pid)]["path"]).name.casefold() == role for pid in pids))
        def passive_snapshot():
            native = passive.native_context()
            metadata, signers, catalogs = {}, {}, {}
            names = {hashlib.sha256(name.encode()).hexdigest(): name for name in TARGET_CLASSES.values()}
            for hwnd, row in before.items():
                observation_budget(deadline)
                if not row["visible"]:
                    continue
                key, process = str(row["pid"]), processes[str(row["pid"])]
                role = targeted_role(names.get(row["class_sha256"]), process["path"], native)
                def binding_check(hwnd=hwnd, row=row, process=process):
                    observation_budget(deadline)
                    pid, classname = wintypes.DWORD(), ctypes.create_unicode_buffer(256)
                    if not api.IsWindow(hwnd) or api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) != row["tid"] or pid.value != row["pid"]:
                        return False
                    count = api.GetClassNameW(hwnd, classname, len(classname))
                    if not 0 < count < 255 or hashlib.sha256(classname.value.encode()).hexdigest() != row["class_sha256"] or bool(api.IsWindowVisible(hwnd)) != row["visible"] or int(api.GetWindow(hwnd, 4) or 0) != row["owner_hwnd"]:
                        return False
                    current = psutil.Process(row["pid"])
                    if current.create_time() != process["created"] or PureWindowsPath(current.exe()) != PureWindowsPath(process["path"]):
                        return False
                    readback = wintypes.DWORD()
                    return bool(api.IsWindow(hwnd) and api.GetWindowThreadProcessId(hwnd, ctypes.byref(readback)) == row["tid"] and readback.value == row["pid"])
                metadata[str(hwnd)] = passive.native_window(hwnd, deadline=deadline,
                    private_root_text=role == "performance", private_owner_pid=row["pid"] if role else None,
                    private_binding_check=binding_check if role else None, operation_scope="read-only" if role else None,
                    collect_body=role is not None, baseline_role=role)
                if key not in signers:
                    try:
                        signers[key] = passive.microsoft_trust(process["path"])
                    except (OSError, RuntimeError, AttributeError) as exc:
                        signers[key] = {"error": passive.failure(exc)}
                if (key not in catalogs and signers[key].get("status") == "0x800b0100"
                        and signers[key].get("state_closed") is True and signers[key].get("trusted") is False
                        and "error" not in signers[key]):
                    try:
                        catalogs[key] = catalog.catalog_trust(process["path"], process["sha256"], native["windows_directory"], deadline, program_files=native["program_files"])
                    except catalog.CatalogFailure as exc:
                        catalogs[key] = {"trust": None, "evidence": exc.evidence, "error": exc.code, "cleanup": list(exc.cleanup)}
            return {"context": native, "windows": metadata, "signers": signers, "catalogs": catalogs}

        def frame(evidence):
            return {"session_id": context["session_id"], "desktop": "WinSta0/Default", "active": True,
                "windows": {str(hwnd): row for hwnd, row in before.items()}, "processes": processes,
                "security": security, "passive": evidence}
        passive_before = infrastructure_check(checks, "guard.passive", passive_snapshot)
        if failure_context is not None:
            failure_context["samples"] = [frame(passive_before)]
        after = infrastructure_check(checks, "guard.window_identity", windows)
        require_stable(checks, "guard.window_identity", before, after, "window", mapping=True, failure_context=failure_context)
        passive_after = infrastructure_check(checks, "guard.passive", passive_snapshot)
        if failure_context is not None:
            failure_context.update(samples=[frame(passive_before), frame(passive_after)])
            capture_comparison(failure_context, passive_before, passive_after, "passive")
        def projection(evidence):
            if not direct_baseline:
                return passive_operation_projection(evidence)
            return direct_baseline_projection(frame(evidence))
        require_stable(checks, "guard.passive", projection(passive_before), projection(passive_after), "passive", failure_context=failure_context)
        for pid, process in processes.items():
            readback = observed_process(int(pid), deadline)
            require_stable(checks, "guard.identity", process, readback, "process", failure_context=failure_context)
        default_desktop(checks)
        after_context = desktop_context(api)
        require_infrastructure(checks, "guard.session", context == after_context and local_session_active(context["session_id"]) is True,
                               session_id=context["session_id"], identity_stable=context == after_context)
        return {"session_id": context["session_id"], "desktop": "WinSta0/Default", "active": True,
                "windows": {str(hwnd): row for hwnd, row in sorted(before.items())}, "processes": processes,
                "security": security, "passive": passive_before}
    except Exception as exc:
        primary = exc
        raise
    finally:
        try:
            infrastructure_check(checks, "desktop.close", lambda: observer_require("snapshot.desktop.close",
                bool(observer_call("snapshot.desktop.close", lambda: api.CloseDesktop(handle)))))
        except InfrastructureFailure as exc:
            if primary is None:
                raise
            record_observer_cleanup(primary, exc.receipt.get("observer_primitive", "snapshot.desktop.close"))


def diagnostic_condition(code, action):
    return observer_call(code, action)


def validate_window_observation(value: dict, source: dict, *, direct_baseline=False, failure_context=None) -> dict:
    """Exact shapes prevent missing/denied data becoming an empty safe desktop."""
    if type(direct_baseline) is not bool:
        raise ValueError("Explicit direct baseline mode required")
    def number(v, *, positive=False):
        return type(v) is int and (0 < v < 2 ** 32 if positive else 0 <= v < 2 ** 32)

    def sha(v):
        return isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) is not None

    if diagnostic_condition('snapshot.validate.envelope.01', lambda: (not isinstance(value, dict))):
        raise ObserverPrimitiveFailure('snapshot.validate.envelope.01', 'Complete source-bound observation required')
    if diagnostic_condition('snapshot.validate.envelope.02', lambda: (set(value) != {"schema", "source", "snapshots"})):
        raise ObserverPrimitiveFailure('snapshot.validate.envelope.02', 'Complete source-bound observation required')
    if diagnostic_condition('snapshot.validate.envelope.03', lambda: (value["schema"] != WINDOW_OBSERVATION_SCHEMA)):
        raise ObserverPrimitiveFailure('snapshot.validate.envelope.03', 'Complete source-bound observation required')
    if diagnostic_condition('snapshot.validate.envelope.04', lambda: (value["source"] != source)):
        raise ObserverPrimitiveFailure('snapshot.validate.envelope.04', 'Complete source-bound observation required')
    if diagnostic_condition('snapshot.validate.envelope.05', lambda: (not isinstance(value["snapshots"], list))):
        raise ObserverPrimitiveFailure('snapshot.validate.envelope.05', 'Complete source-bound observation required')
    if diagnostic_condition('snapshot.validate.envelope.06', lambda: (len(value["snapshots"]) != 2)):
        raise ObserverPrimitiveFailure('snapshot.validate.envelope.06', 'Complete source-bound observation required')
    for s in value["snapshots"]:
        if diagnostic_condition('snapshot.validate.snapshot.01', lambda s=s: (not isinstance(s, dict))):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.01', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.02', lambda s=s: (not {"session_id", "desktop", "active", "windows", "processes", "security"} <= set(s))):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.02', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.03', lambda s=s: (set(s) - {"session_id", "desktop", "active", "windows", "processes", "security", "passive", "non_target_inventory"})):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.03', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.04', lambda s=s: (not number(s["session_id"], positive=True))):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.04', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.05', lambda s=s: (s["desktop"] != "WinSta0/Default")):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.05', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.06', lambda s=s: (s["active"] is not True)):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.06', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.07', lambda s=s: (not isinstance(s["windows"], dict))):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.07', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.08', lambda s=s: (len(s["windows"]) > 256)):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.08', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.09', lambda s=s: (not isinstance(s["processes"], dict))):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.09', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.10', lambda s=s: (len(s["processes"]) > 32)):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.10', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.11', lambda s=s: (not isinstance(s["security"], dict))):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.11', 'Bounded readable active desktop required')
        if diagnostic_condition('snapshot.validate.snapshot.12', lambda s=s: (set(s["security"]) != SECURITY_PROCESSES)):
            raise ObserverPrimitiveFailure('snapshot.validate.snapshot.12', 'Bounded readable active desktop required')
        for key, p in s["processes"].items():
            if diagnostic_condition('snapshot.validate.process.01', lambda p=p: (not isinstance(p, dict))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.01', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.02', lambda p=p: (set(p) != {"pid", "created", "path", "sha256", "session_id"})):
                raise ObserverPrimitiveFailure('snapshot.validate.process.02', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.03', lambda p=p: (not number(p["pid"], positive=True))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.03', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.04', lambda key=key, p=p: (key != str(p["pid"]))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.04', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.05', lambda p=p: (type(p["created"]) not in (int, float))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.05', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.06', lambda p=p: (not math.isfinite(p["created"]))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.06', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.07', lambda p=p: (p["created"] <= 0)):
                raise ObserverPrimitiveFailure('snapshot.validate.process.07', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.08', lambda p=p: (not isinstance(p["path"], str))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.08', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.09', lambda p=p: (not 0 < len(p["path"]) <= 1024)):
                raise ObserverPrimitiveFailure('snapshot.validate.process.09', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.10', lambda p=p: (not Path(p["path"]).is_absolute())):
                raise ObserverPrimitiveFailure('snapshot.validate.process.10', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.11', lambda p=p: (not sha(p["sha256"]))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.11', 'Exact process identity required')
            if diagnostic_condition('snapshot.validate.process.12', lambda p=p: (not number(p["session_id"]))):
                raise ObserverPrimitiveFailure('snapshot.validate.process.12', 'Exact process identity required')
        used = set()
        for key, w in s["windows"].items():
            if diagnostic_condition('snapshot.validate.window.01', lambda w=w: (not isinstance(w, dict))):
                raise ObserverPrimitiveFailure('snapshot.validate.window.01', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.02', lambda w=w: (set(w) != {"hwnd", "tid", "pid", "visible", "owner_hwnd", "class_sha256"})):
                raise ObserverPrimitiveFailure('snapshot.validate.window.02', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.03', lambda w=w: (type(w["hwnd"]) is not int)):
                raise ObserverPrimitiveFailure('snapshot.validate.window.03', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.04', lambda w=w: (not 0 < w["hwnd"] < 2 ** 64)):
                raise ObserverPrimitiveFailure('snapshot.validate.window.04', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.05', lambda key=key, w=w: (key != str(w["hwnd"]))):
                raise ObserverPrimitiveFailure('snapshot.validate.window.05', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.06', lambda w=w: (not number(w["tid"], positive=True))):
                raise ObserverPrimitiveFailure('snapshot.validate.window.06', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.07', lambda w=w: (not number(w["pid"], positive=True))):
                raise ObserverPrimitiveFailure('snapshot.validate.window.07', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.08', lambda w=w: (type(w["visible"]) is not bool)):
                raise ObserverPrimitiveFailure('snapshot.validate.window.08', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.09', lambda w=w: (type(w["owner_hwnd"]) is not int)):
                raise ObserverPrimitiveFailure('snapshot.validate.window.09', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.10', lambda w=w: (not 0 <= w["owner_hwnd"] < 2 ** 64)):
                raise ObserverPrimitiveFailure('snapshot.validate.window.10', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.11', lambda w=w: (not sha(w["class_sha256"]))):
                raise ObserverPrimitiveFailure('snapshot.validate.window.11', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.12', lambda s=s, w=w: (str(w["pid"]) not in s["processes"])):
                raise ObserverPrimitiveFailure('snapshot.validate.window.12', 'Exact window ownership required')
            if diagnostic_condition('snapshot.validate.window.13', lambda s=s, w=w: (s["processes"][str(w["pid"])]["session_id"] != s["session_id"])):
                raise ObserverPrimitiveFailure('snapshot.validate.window.13', 'Exact window ownership required')
            used.add(str(w["pid"]))
        seen = set()
        for role, pids in s["security"].items():
            if diagnostic_condition('snapshot.validate.security.01', lambda pids=pids: (not isinstance(pids, list))):
                raise ObserverPrimitiveFailure('snapshot.validate.security.01', 'Complete security telemetry required')
            if diagnostic_condition('snapshot.validate.security.02', lambda pids=pids: (len(pids) > 16)):
                raise ObserverPrimitiveFailure('snapshot.validate.security.02', 'Complete security telemetry required')
            if diagnostic_condition('snapshot.validate.security.03', lambda pids=pids: (any(not number(pid, positive=True) for pid in pids))):
                raise ObserverPrimitiveFailure('snapshot.validate.security.03', 'Complete security telemetry required')
            for pid in pids:
                if diagnostic_condition('snapshot.validate.security_identity.01', lambda pid=pid, seen=seen: (pid in seen)):
                    raise ObserverPrimitiveFailure('snapshot.validate.security_identity.01', 'Security process identity mismatch')
                if diagnostic_condition('snapshot.validate.security_identity.02', lambda pid=pid, s=s: (str(pid) not in s["processes"])):
                    raise ObserverPrimitiveFailure('snapshot.validate.security_identity.02', 'Security process identity mismatch')
                if diagnostic_condition('snapshot.validate.security_identity.03', lambda pid=pid, role=role, s=s: (Path(s["processes"][str(pid)]["path"]).name.casefold() != role)):
                    raise ObserverPrimitiveFailure('snapshot.validate.security_identity.03', 'Security process identity mismatch')
                seen.add(pid)
                used.add(str(pid))
        if diagnostic_condition('snapshot.validate.coverage.01', lambda seen=seen: (len(seen) > 16)):
            raise ObserverPrimitiveFailure('snapshot.validate.coverage.01', 'Exact bounded process coverage required')
        if diagnostic_condition('snapshot.validate.coverage.02', lambda s=s, used=used: (used != set(s["processes"]))):
            raise ObserverPrimitiveFailure('snapshot.validate.coverage.02', 'Exact bounded process coverage required')
        if "non_target_inventory" in s:
            validate_non_target_inventory(s["non_target_inventory"])
        if "passive" in s:
            passive.validate_evidence(s["passive"], s["windows"], s["processes"])
    observer_require("snapshot.inventory.schema", ("non_target_inventory" in value["snapshots"][0]) == ("non_target_inventory" in value["snapshots"][1]))
    left = operation_snapshot(value["snapshots"][0], direct_baseline=direct_baseline)
    right = operation_snapshot(value["snapshots"][1], direct_baseline=direct_baseline)
    if left != right:
        predicate = stability_predicate(left, right, "snapshot")
        if failure_context is not None:
            capture_comparison(failure_context, left, right, "snapshot")
        raise InfrastructureFailure("guard.snapshot", {"snapshot_stable": False}, ObserverPrimitiveFailure(predicate))
    result = dict(value["snapshots"][0])
    if "non_target_inventory" in result:
        result["non_target_inventory_readback"] = value["snapshots"][1]["non_target_inventory"]
    return result


def observe_windows(checks: dict, source: dict, *, direct_baseline=False, failure_context=None) -> dict:
    if type(direct_baseline) is not bool:
        raise ValueError("Explicit direct baseline mode required")
    if failure_context is not None:
        previous = failure_context.get("samples", [])
        failure_context.pop("encoded", None)
        failure_context.update(source=source, scope="parent-observation", stage="runtime",
                               samples=[], prior_snapshots=previous if type(previous) is list and len(previous) <= 2 else [], comparison=None)
    try:
        value = infrastructure_check(checks, "guard.observe", lambda: run_json(
            *(observation_command(source, direct_baseline=True) if direct_baseline else observation_command(source)), role="observation", timeout=15))
    except InfrastructureFailure as exc:
        if failure_context is not None and exc.failure_observation is not None:
            failure_context["encoded"] = exc.failure_observation
        raise
    runtime = value.pop("observer_runtime")
    if failure_context is not None:
        failure_context.pop("encoded", None)
        samples = value.get("snapshots", [])
        failure_context.update(source=source, scope="parent-observation", stage="validation", samples=samples,
                               prior_snapshots=[], comparison=None)
    observed = infrastructure_check(checks, "guard.observe", lambda: validate_window_observation(value, source, direct_baseline=True, failure_context=failure_context) if direct_baseline else validate_window_observation(value, source))
    checks["guard.observe"]["child_process"] = runtime
    return observed


def read_owned_handle(api, handle, *, include_image=True, exit_times=False):
    class FileTime(ctypes.Structure):
        _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]
    api.GetProcessId.argtypes, api.GetProcessId.restype = [ctypes.c_void_p], ctypes.c_uint32
    api.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(FileTime)] * 4
    api.GetProcessTimes.restype = ctypes.c_int32
    api.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    api.QueryFullProcessImageNameW.restype = ctypes.c_int32
    pid = observer_call("owned.handle.pid", lambda: api.GetProcessId(handle))
    observer_require("owned.handle.pid", type(pid) is int and 0 < pid < 2**32)
    times = [FileTime() for _ in range(4)]
    observer_require("owned.handle.times", bool(observer_call("owned.handle.times", lambda:
        api.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)))))
    creation = (int(times[0].high) << 32) | int(times[0].low)
    observer_require("owned.handle.times", creation > 0)
    if not include_image:
        api.GetExitCodeProcess.argtypes, api.GetExitCodeProcess.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int32
        code = ctypes.c_uint32()
        observer_require("owned.handle.times", bool(observer_call("owned.handle.times", lambda: api.GetExitCodeProcess(handle, ctypes.byref(code)))))
        exited = ((int(times[1].high) << 32) | int(times[1].low)) > 0
        result = {"pid": pid, "creation": creation, "exit_code": int(code.value), "exited": exited}
        if exit_times:
            result["exit_filetime"] = (int(times[1].high) << 32) | int(times[1].low)
        return result
    text, count = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024)
    observer_require("owned.handle.image", bool(observer_call("owned.handle.image", lambda:
        api.QueryFullProcessImageNameW(handle, 0, text, ctypes.byref(count)))) and 0 < count.value < 1024)
    image = observer_call("owned.handle.image", lambda: local_image_path(text.value).resolve(strict=True))
    return {"pid": pid, "creation": creation, "path": image}


def close_owned_handle(binding):
    observer_require("owned.handle.close", bool(observer_call("owned.handle.close", lambda:
        binding["api"].CloseHandle(binding["handle"]))))


def hold_owned_handle(pid, path, launcher=None, *, terminate_owned=False):
    if type(terminate_owned) is not bool:
        raise RuntimeError("Explicit owned handle access required")
    api = observer_call("owned.handle.api", lambda: ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800))
    api.OpenProcess.argtypes, api.OpenProcess.restype = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32], ctypes.c_void_p
    api.CloseHandle.argtypes, api.CloseHandle.restype = [ctypes.c_void_p], ctypes.c_int32
    access = 0x101001 if terminate_owned else 0x1000  # query + optional terminate/synchronize
    handle = observer_call("owned.handle.open", lambda: api.OpenProcess(access, False, pid))
    observer_require("owned.handle.open", bool(handle))
    binding = {"api": api, "handle": handle, "terminate_owned": terminate_owned}
    primary = None
    try:
        identity = read_owned_handle(api, handle)
        observer_require("owned.handle.binding", identity["pid"] == pid and identity["path"] == path)
        if launcher is not None:
            borrowed = observer_call("owned.handle.launcher", lambda: int(launcher._handle))
            observer_require("owned.handle.launcher", 0 < borrowed < 2**64)
            observer_require("owned.handle.binding", read_owned_handle(api, borrowed) == identity)
        observer_require("owned.handle.binding", read_owned_handle(api, handle) == identity)
        binding["identity"] = identity
        return binding
    except Exception as exc:
        primary = exc
        raise
    finally:
        if primary is not None:
            try:
                close_owned_handle(binding)
            except ObserverPrimitiveFailure as exc:
                record_observer_cleanup(primary, exc.code)


def stop_owned_handle(binding, timeout):
    """Terminate/wait the retained native object, never a newly looked-up PID."""
    if binding.get("terminate_owned") is not True or type(timeout) not in (int, float) or not 0 < timeout <= 5:
        raise RuntimeError("Bounded retained owned stop required")
    api, handle = binding["api"], binding["handle"]
    before = read_owned_handle(api, handle, include_image=False)
    identity = binding["identity"]
    if (before["pid"], before["creation"]) != (identity["pid"], identity["creation"]):
        raise RuntimeError("Retained stop generation differs")
    forced = not before["exited"]
    if not forced and before["exit_code"] != 0:
        raise RuntimeError("Retained process naturally failed before stop")
    if not before["exited"]:
        api.TerminateProcess.argtypes, api.TerminateProcess.restype = [ctypes.c_void_p, ctypes.c_uint32], ctypes.c_int32
        api.WaitForSingleObject.argtypes, api.WaitForSingleObject.restype = [ctypes.c_void_p, ctypes.c_uint32], ctypes.c_uint32
        if not api.TerminateProcess(handle, 1) or api.WaitForSingleObject(handle, max(1, int(timeout * 1000))) != 0:
            raise RuntimeError("Retained owned stop failed")
    after = read_owned_handle(api, handle, include_image=False)
    if ((after["pid"], after["creation"]) != (identity["pid"], identity["creation"])
            or not after["exited"] or after["exit_code"] != (1 if forced else 0)):
        raise RuntimeError("Retained owned stop terminal unproven")
    return forced


def bind_owned_process(psutil, process, path, proof, parent_pid, parent_binding, checks):
    """Fresh child/parent readbacks surround an exact file proof; never trust a PID alone."""
    before = psutil.Process(process.pid)
    birth, actual_path, actual_parent = before.create_time(), Path(before.exe()).resolve(), before.ppid()
    valid_birth = type(birth) in (int, float) and math.isfinite(birth) and birth > 0
    require_infrastructure(checks, "process.track", valid_birth and actual_path == path and actual_parent == parent_pid,
                           pid=process.pid, same_image=actual_path == path, same_birth=valid_birth)
    parent = psutil.Process(parent_pid)
    parent_before = (parent.create_time(), Path(parent.exe()).resolve())
    parent_birth_valid = type(parent_before[0]) in (int, float) and math.isfinite(parent_before[0]) and parent_before[0] > 0
    require_infrastructure(checks, "process.parent", parent_birth_valid and parent_before == parent_binding,
                           pid=parent_pid, same_birth=parent_before[0] == parent_binding[0],
                           same_image=parent_before[1] == parent_binding[1])
    require_infrastructure(checks, "process.child_birth", birth >= parent_before[0],
                           pid=process.pid, birth_order_valid=birth >= parent_before[0])
    infrastructure_check(checks, "process.child_hash", lambda: signatures._bound_file(path, proof["bytes"], proof["sha256"]))
    after, parent_after = psutil.Process(process.pid), psutil.Process(parent_pid)
    same = (after.create_time() == birth and Path(after.exe()).resolve() == path and after.ppid() == parent_pid
            and (parent_after.create_time(), Path(parent_after.exe()).resolve()) == parent_before)
    require_infrastructure(checks, "process.track", same, pid=process.pid, identity_stable=same)
    return birth, path


def guard_window_scope(current: dict, baseline: dict, scope: str, tracked: dict, image: Path,
                       image_sha256: str, checks: dict, *, allow_preexisting_paging_notice=False, failure_context=None) -> set[int]:
    require_infrastructure(checks, "guard.scope", scope in WINDOW_SCOPES, scope_valid=scope in WINDOW_SCOPES)
    require_stable(checks, "guard.baseline", {k: current[k] for k in ("session_id", "desktop", "active")},
                   {k: baseline[k] for k in ("session_id", "desktop", "active")}, "snapshot", failure_context=failure_context)
    for pid, before in baseline["processes"].items():
        if not any(w["pid"] == before["pid"] for w in baseline["windows"].values()):
            continue
        require_stable(checks, "guard.baseline", before, current["processes"].get(pid), "process", pid=before["pid"], failure_context=failure_context)
    for hwnd, before in baseline["windows"].items():
        now = current["windows"].get(hwnd)
        require_stable(checks, "guard.baseline", before, now, "window", hwnd=before["hwnd"], failure_context=failure_context)
    security_pids = {pid for pids in current["security"].values() for pid in pids}
    counts = {role.removesuffix(".exe") + "_count": len(pids) for role, pids in current["security"].items()}
    visible_security = any(w["visible"] and w["pid"] in security_pids for w in current["windows"].values())
    require_infrastructure(checks, "guard.security", not visible_security, visible=visible_security,
                           security_count=sum(counts.values()), **counts)
    product_windows = set()
    for w in current["windows"].values():
        if not w["visible"]:
            continue
        classification = {}
        if passive.background_role(current, baseline, w, classification, operation_scope=scope,
                                   allow_preexisting_paging_notice=allow_preexisting_paging_notice) is not None:
            continue
        pid = w["pid"]
        infrastructure_check(checks, "guard.new_owner", lambda classification=classification, pid=pid: observer_require(
            classification.get("predicate", "snapshot.guard.untracked"), pid in tracked),
            owner_tracked=pid in tracked, pid=pid, hwnd=w["hwnd"])
        p = current["processes"][str(pid)]
        birth, path = tracked[pid]
        same = p["created"] == birth and Path(p["path"]) == path
        require_infrastructure(checks, "guard.process", same, identity_stable=same, pid=pid, hwnd=w["hwnd"])
        # Silent installation has no approved visible installer window contract.
        require_infrastructure(checks, "guard.setup_window", scope == "login-visibility",
                               visible=True, hwnd=w["hwnd"])
        require_infrastructure(checks, "guard.image_only", Path(p["path"]) == image and p["sha256"] == image_sha256,
                               same_image=Path(p["path"]) == image, hwnd=w["hwnd"], pid=pid)
        uia = current.get("passive", {}).get("windows", {}).get(str(w["hwnd"]), {}).get("uia", {})
        no_prompt = passive.root_nonmodal(uia) and uia.get("pid") == pid and uia.get("native_hwnd") == w["hwnd"]
        require_infrastructure(checks, "guard.passive", no_prompt, hwnd=w["hwnd"], pid=pid)
        product_windows.add(w["hwnd"])
    return product_windows


def owned_visible_windows(tracked, image, checks):
    """Enumerate candidates only; foreign window churn grants no action authority."""
    from ctypes import wintypes

    api = infrastructure_check(checks, "windows.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
    api.GetWindowThreadProcessId.argtypes, api.GetWindowThreadProcessId.restype = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD
    api.IsWindowVisible.argtypes, api.IsWindowVisible.restype = [wintypes.HWND], wintypes.BOOL
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    api.EnumWindows.argtypes, api.EnumWindows.restype = [callback_type, wintypes.LPARAM], wintypes.BOOL
    rows, failures = {}, []
    deadline, seen = time.monotonic() + 12, 0

    @callback_type
    def collect(hwnd, _):
        nonlocal seen
        try:
            seen += 1
            require_infrastructure(checks, "windows.count", seen <= 256 and time.monotonic() < deadline, window_count=seen)
            pid = wintypes.DWORD()
            tid = api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if tid and pid.value in tracked and tracked[pid.value][1] == image and api.IsWindowVisible(hwnd):
                require_infrastructure(checks, "windows.count", len(rows) < 32, window_count=len(rows))
                rows[int(hwnd)] = pid.value
            return True
        except Exception as exc:
            failures.append(exc)
            return False

    complete = infrastructure_check(checks, "windows.enumerate", lambda: api.EnumWindows(collect, 0))
    if failures:
        raise failures[0]
    require_infrastructure(checks, "windows.enumerate", bool(complete), win32_error=0 if complete else win32_error())
    return rows


def valid_gui_target(value):
    return (type(value) is dict and set(value) == {"hwnd", "pid", "created", "path", "bytes", "sha256", "native_creation_filetime"}
        and all(type(value[k]) is int and 0 < value[k] < 2**64 for k in ("hwnd", "bytes", "native_creation_filetime"))
        and type(value["pid"]) is int and 0 < value["pid"] < 2**32
        and type(value["created"]) in (int, float) and math.isfinite(value["created"]) and value["created"] > 0
        and type(value["path"]) is str and 0 < len(value["path"]) <= 4096 and Path(value["path"]).is_absolute()
        and not any(ord(c) < 32 for c in value["path"])
        and type(value["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None)


def valid_gui_binding(value, source, target, *, runtime=False):
    keys = {"schema", "source", "target", "native_binding", "bound", "target_root_facts",
            "target_nonmodal_diagnostics"} | ({"observer_runtime"} if runtime else set())
    native = value.get("native_binding") if type(value) is dict else None
    return (type(value) is dict and set(value) == keys and value["schema"] == "costflow.bound_gui_target.v1"
            and value["source"] == source and value["target"] == target and value["bound"] is True
            and valid_target_root_facts(value["target_root_facts"])
            and all(value["target_root_facts"][key] for key in TARGET_IDENTITY_FACTS)
            and valid_target_nonmodal_diagnostics(value["target_nonmodal_diagnostics"])
            and value["target_root_facts"]["root_nonmodal"] == value["target_nonmodal_diagnostics"]["root_nonmodal"]
            and type(native) is list and len(native) == 3 and type(native[0]) is int and 0 < native[0] < 2**32
            and type(native[1]) is int and native[1] == target["pid"] and type(native[2]) is str
            and re.fullmatch(r"[0-9a-f]{64}", native[2]) is not None)


def valid_product_gui_binding(value, source, target, product_role, *, runtime=False):
    """A separate product receipt; it never substitutes for the Qt fixture root."""
    if (type(product_role) is not str or product_role not in {"login", "splash", "updater-progress"}
            or not valid_gui_target(target) or type(value) is not dict
            or value.get("schema") != "costflow.bound_product_target.v1"
            or value.get("product_role") != product_role):
        return False
    projected = {key: item for key, item in value.items() if key != "product_role"}
    projected["schema"] = "costflow.bound_gui_target.v1"
    if not valid_gui_binding(projected, source, target, runtime=runtime):
        return False
    facts = value["target_root_facts"]
    diagnostic = value["target_nonmodal_diagnostics"]
    properties = diagnostic["properties"]
    errors_allowed = (diagnostic["property_errors"] == {} or product_role == "updater-progress"
        and properties["offscreen"] == "unsupported" and diagnostic["property_errors"] == {
            "offscreen":{"predicate":"passive.uia.offscreen.unsupported","hresult":"0x00000000",
                         "cleanup_reported":False,"canonical_unsupported":True}})
    return (diagnostic["unknown_property_error"] is False and errors_allowed
            and properties["window_pattern"] == "true"
            and all(properties[key] in {"true", "false"} for key in ("is_modal", "is_dialog"))
            and (product_role in {"login", "updater-progress"} or facts["root_nonmodal"] is True))


def gui_target_native_identity(hwnd, pid, identity, proof, binding, checks):
    from ctypes import wintypes

    import psutil

    api = infrastructure_check(checks, "window.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
    api.IsWindow.argtypes, api.IsWindow.restype = [wintypes.HWND], wintypes.BOOL
    api.IsWindowVisible.argtypes, api.IsWindowVisible.restype = [wintypes.HWND], wintypes.BOOL
    api.GetWindowThreadProcessId.argtypes, api.GetWindowThreadProcessId.restype = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD
    api.GetClassNameW.argtypes, api.GetClassNameW.restype = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int

    def read():
        require_infrastructure(checks, "process.track", read_owned_handle(binding["api"], binding["handle"]) == binding["identity"], pid=pid)
        process = psutil.Process(pid)
        require_infrastructure(checks, "guard.process", (process.create_time(), Path(process.exe()).resolve()) == identity,
                               pid=pid, hwnd=hwnd)
        signatures._bound_file(identity[1], proof["bytes"], proof["sha256"])
        owner, classname = wintypes.DWORD(), ctypes.create_unicode_buffer(256)
        require_infrastructure(checks, "window.alive", bool(api.IsWindow(hwnd) and api.IsWindowVisible(hwnd)), hwnd=hwnd)
        tid = api.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        require_infrastructure(checks, "app.close_owner", bool(tid) and owner.value == pid, same_pid=owner.value == pid, hwnd=hwnd, pid=pid)
        require_infrastructure(checks, "window.class", 0 < api.GetClassNameW(hwnd, classname, len(classname)) < 255, hwnd=hwnd)
        return (tid, owner.value, hashlib.sha256(classname.value.encode()).hexdigest())

    return read()


def bind_gui_target(hwnd, pid, identity, proof, binding, checks, *, deadline=None):
    """Exact owned app identity for reading; this alone grants no close action."""
    default_desktop(checks)
    context = desktop_context()
    require_infrastructure(checks, "guard.session", context.get("session_query_succeeded") is True
        and context.get("session_id") == local_process_session(pid) == local_process_session(os.getpid())
        and local_session_active(context.get("session_id")) is True and all(context.get(k) is True for k in
        ("station_available", "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default")), **context)
    def read():
        return gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
    require_infrastructure(checks, "window.kind", window_kind(hwnd, checks) == "login-candidate", hwnd=hwnd)
    before = read()
    metadata = infrastructure_check(checks, "guard.passive", lambda: passive.native_window(hwnd, deadline=deadline if deadline is not None else time.monotonic() + 12))
    uia = metadata.get("uia", {})
    diagnostics = target_nonmodal_diagnostics(uia)
    facts = {"root_read_succeeded": "error" not in metadata and "error" not in uia,
             "root_owner_matches": metadata.get("root_owner_hwnd") == hwnd,
             "root_parent_zero": metadata.get("parent_hwnd") == 0,
             "root_is_window": uia.get("control_type_id") == 50032,
             "root_nonmodal": diagnostics["root_nonmodal"],
             "root_pid_matches": uia.get("pid") == pid, "root_hwnd_matches": uia.get("native_hwnd") == hwnd}
    try:
        # Normal app login/startup windows may be dialogs or modal. Nonmodal
        # telemetry grants no permission and is not an identity/read gate.
        require_infrastructure(checks, "guard.passive", all(facts[key] for key in TARGET_IDENTITY_FACTS),
                               hwnd=hwnd, pid=pid, **facts)
    finally:
        checks["guard.passive"]["target_nonmodal_diagnostics"] = diagnostics
    require_stable(checks, "guard.window_identity", before, read(), "window", hwnd=hwnd, pid=pid)
    default_desktop(checks)
    require_infrastructure(checks, "guard.session", context == desktop_context(), hwnd=hwnd, pid=pid)

    return before


def bind_product_gui_target(hwnd, pid, identity, proof, binding, checks, *, deadline, product_role):
    if product_role == "login":
        return bind_gui_target(hwnd, pid, identity, proof, binding, checks, deadline=deadline)
    observer_require("snapshot.json.envelope", product_role in {"splash", "updater-progress"})
    default_desktop(checks)
    context = desktop_context()
    observer_require("owned.handle.binding", context.get("session_query_succeeded") is True
        and context.get("session_id") == local_process_session(pid) == local_process_session(os.getpid())
        and local_session_active(context.get("session_id")) is True and all(context.get(key) is True for key in
        ("station_available", "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default")))
    if product_role == "splash":
        observer_require("owned.handle.binding", window_kind(hwnd, checks) == "shipping-splash")
    before = gui_target_native_identity(hwnd, pid, identity, proof, binding, checks)
    if product_role == "updater-progress":
        from scripts import cloud_windows_owned_product as owned

        metadata = owned.progress_root_facts(hwnd, pid, identity, proof, binding, checks, deadline)
    else:
        metadata = passive.native_window(hwnd, deadline=deadline)
    uia = metadata.get("uia", {})
    diagnostics = target_nonmodal_diagnostics(uia)
    facts = {"root_read_succeeded": "error" not in metadata and "error" not in uia,
             "root_owner_matches": metadata.get("root_owner_hwnd") == hwnd,
             "root_parent_zero": metadata.get("parent_hwnd") == 0,
             "root_is_window": uia.get("control_type_id") == 50032,
             "root_nonmodal": diagnostics["root_nonmodal"],
             "root_pid_matches": uia.get("pid") == pid, "root_hwnd_matches": uia.get("native_hwnd") == hwnd}
    observer_require("owned.handle.binding", all(value for key, value in facts.items()
        if key != "root_nonmodal" or product_role == "splash"))
    checks["guard.passive"] = {"conditions": facts, "target_nonmodal_diagnostics": diagnostics}
    observer_require("owned.handle.binding", before == gui_target_native_identity(hwnd, pid, identity, proof, binding, checks))
    default_desktop(checks)
    observer_require("owned.handle.binding", context == desktop_context())
    return before


def guard_owned_window_kinds(current, product_windows, proved_login_windows, checks):
    """Only HWNDs proved to belong to the exact tracked CostFlow image."""
    for w in current["windows"].values():
        if w["hwnd"] in product_windows:
            kind = window_kind(w["hwnd"], checks)
            same_hwnd = w["pid"] not in proved_login_windows or w["hwnd"] == proved_login_windows[w["pid"]]
            require_infrastructure(checks, "guard.login_hwnd", kind != "login-candidate" or same_hwnd,
                                   expected_hwnd=same_hwnd, hwnd=w["hwnd"])


def window_kind(hwnd: int, checks: dict | None = None) -> str:
    from ctypes import wintypes

    checks = {} if checks is None else checks
    user32 = infrastructure_check(checks, "window.api", lambda: ctypes.WinDLL("user32", use_last_error=True))
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    alive = bool(user32.IsWindow(hwnd))
    require_infrastructure(checks, "window.alive", alive, is_window=alive, hwnd=hwnd)
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    title, classname = ctypes.create_unicode_buffer(512), ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, title, len(title))
    available = bool(user32.GetClassNameW(hwnd, classname, len(classname)))
    error = 0 if available else win32_error()
    require_infrastructure(checks, "window.class", available, class_available=available, hwnd=hwnd, win32_error=error)
    tk = classname.value == "TkTopLevel"
    qt = classname.value.startswith("Qt")
    expected_title = title.value == "CostFlow_X"
    require_infrastructure(checks, "window.kind", tk or qt and expected_title, class_is_tk=tk, class_is_qt=qt,
                           title_is_expected=expected_title, hwnd=hwnd)
    return "shipping-splash" if tk else "login-candidate"


def visible_element(element: dict) -> bool:
    return (element.get("isOffscreen") is False and element.get("isEnabled") is True
            and all(type(element.get(k)) in {int, float} and math.isfinite(element[k])
                    and element[k] > 0 for k in ("width", "height")))


def tree_elements(tree: dict, checks: dict | None = None):
    checks = {} if checks is None else checks
    windows = tree.get("windows") if isinstance(tree, dict) else None
    valid = isinstance(windows, list) and len(windows) <= 16
    require_infrastructure(checks, "uia.tree_windows", valid, tree_mapping=isinstance(tree, dict),
                           window_count=len(windows) if isinstance(windows, list) else None)
    count = 0

    def descend(elements, depth):
        nonlocal count
        require_infrastructure(checks, "uia.tree_depth", isinstance(elements, list) and depth <= 32,
                               elements_mapping=isinstance(elements, list), depth=depth)
        for element in elements:
            count += 1
            require_infrastructure(checks, "uia.tree_element", count <= 4096 and isinstance(element, dict),
                                   element_mapping=isinstance(element, dict), element_count=count)
            yield element
            yield from descend(element.get("children", []), depth + 1)

    for window in windows:
        mapped = isinstance(window, dict)
        hwnd = window.get("hwnd") if mapped else None
        valid = mapped and type(hwnd) is int and 0 < hwnd < 2**64 and "dpiError" not in window
        require_infrastructure(checks, "uia.tree_hwnd", valid, element_mapping=mapped,
                               hwnd=hwnd if type(hwnd) is int else None)
        for element in descend(window.get("elements"), 0):
            yield window["hwnd"], element


def select_username(tree: dict, read_value, checks: dict | None = None) -> dict:
    checks = {} if checks is None else checks
    matches = []
    for hwnd, element in tree_elements(tree, checks):
        if (element.get("type") not in {"Edit", "TextBox"} or not visible_element(element)
                or element.get("isPassword") is True):
            continue
        selector = element.get("selector")
        valid = isinstance(selector, str) and 0 < len(selector) <= 256
        require_infrastructure(checks, "uia.selector", valid, selector_valid=valid, hwnd=hwnd)
        value = read_value(selector, hwnd)
        same_id = isinstance(value, dict) and value.get("elementId") == selector
        require_infrastructure(checks, "app.value_binding", same_id, element_id_matches=same_id, hwnd=hwnd)
        if value.get("text") == acceptance.USERNAME:
            matches.append({"selector": selector, "hwnd": hwnd, "type": element["type"],
                            "width": element["width"], "height": element["height"]})
    if not matches:
        raise LookupError("Remembered username not visible yet")
    require_infrastructure(checks, "uia.unique", len(matches) == 1, match_count=len(matches))
    return matches[0]


def loopback_payloads(full: Path, sha256: str, *, version: str = "2.4.6") -> dict[str, bytes]:
    historical_identity(version)
    row = {"PackageId": "CostFlow", "Version": version, "Type": "Full", "FileName": full.name,
           "Size": full.stat().st_size, "SHA256": sha256.upper()}
    with full.open("rb") as stream:
        row["SHA1"] = hashlib.file_digest(stream, "sha1").hexdigest().upper()  # noqa: S324
    return {"/velopack/releases.win.json": json.dumps({"Assets": [row]}, separators=(",", ":")).encode(),
            "/manifest.json": json.dumps({"latest_version": version, "min_supported_version": version},
                                          separators=(",", ":")).encode()}


def loopback_server(payloads: dict[str, bytes]):
    class Feed(http.server.BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def do_GET(self):  # noqa: N802
            route = urllib.parse.urlsplit(self.path).path
            kind = {"/manifest.json": "manifest", "/velopack/releases.win.json": "velopack"}.get(route)
            counter = ("selfcheck_" if self.headers.get("X-CostFlow-Diagnostic-Selfcheck") == "1" else "app_") + kind if kind else "other"
            with self.server._costflow_lock:
                self.server._costflow_requests[counter] = min(2 ** 31 - 1, self.server._costflow_requests[counter] + 1)
            payload = payloads.get(route)
            if payload is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Feed)
    server.daemon_threads = True
    server._costflow_lock = threading.Lock()
    server._costflow_requests = dict.fromkeys(("selfcheck_manifest", "selfcheck_velopack", "app_manifest", "app_velopack", "other"), 0)
    server._costflow_http_errors = 0
    server._costflow_thread = None
    server._costflow_serve_failure = None
    server._costflow_shutdown_failure = None

    def safe_http_error(_request, _client_address):
        with server._costflow_lock:
            server._costflow_http_errors = min(2 ** 31 - 1, server._costflow_http_errors + 1)

    server.handle_error = safe_http_error
    return server


def start_loopback(server):
    def serve():
        try:
            server.serve_forever(poll_interval=0.1)
        except Exception as exc:
            server._costflow_serve_failure = InfrastructureFailure("loopback.health", {}, exc).receipt
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    server._costflow_thread = thread


def loopback_selfcheck(server, payloads: dict[str, bytes], checks: dict, *, timeout=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for route in ("/manifest.json", "/velopack/releases.win.json"):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{route}?_t=synthetic",
                                          headers={"X-CostFlow-Diagnostic-Selfcheck": "1"})
        seconds = 2 if timeout is None else min(2, timeout())
        if not 0 < seconds <= 2:
            raise RuntimeError("Loopback selfcheck budget exhausted")
        with opener.open(request, timeout=seconds) as response:
            actual = response.read(65537)
            require_infrastructure(checks, "loopback.selfcheck", response.status == 200 and actual == payloads[route],
                                   payload_bytes=len(actual), hash_matches=actual == payloads[route], bound_loopback=True)


def loopback_health(server, checks: dict):
    alive = server._costflow_thread is not None and server._costflow_thread.is_alive()
    conditions = {"http_errors": server._costflow_http_errors,
                  "thread_started": server._costflow_thread is not None, "serving_alive": alive,
                  "serve_failed": bool(server._costflow_serve_failure)}
    if server._costflow_serve_failure:
        failure = InfrastructureFailure("loopback.health", conditions)
        failure.receipt.update(server._costflow_serve_failure)
        failure.receipt["conditions"] = primitive_conditions(conditions)
        checks["loopback.health"] = {"state": "failed", **failure.receipt}
        raise failure
    require_infrastructure(checks, "loopback.health", server._costflow_http_errors == 0 and alive, **conditions)


def stop_loopback(server, checks: dict | None = None):
    checks = {} if checks is None else checks
    thread = server._costflow_thread
    shutdown = None
    try:
        if thread is not None and thread.is_alive():
            def bounded_shutdown():
                try:
                    server.shutdown()
                except Exception as exc:
                    server._costflow_shutdown_failure = InfrastructureFailure("loopback.shutdown", {}, exc).receipt
            shutdown = threading.Thread(target=bounded_shutdown, daemon=True)
            shutdown.start()
            shutdown.join(timeout=2)
            require_infrastructure(checks, "loopback.shutdown_wait", not shutdown.is_alive(),
                                   timeout_seconds=2, timed_out=shutdown.is_alive(), thread_started=True)
            if server._costflow_shutdown_failure:
                failure = InfrastructureFailure("loopback.shutdown", {"shutdown_failed": True})
                failure.receipt.update(server._costflow_shutdown_failure)
                failure.receipt["conditions"] = {"shutdown_failed": True}
                raise failure
    finally:
        server.server_close()
    if thread is not None:
        thread.join(timeout=2)
        require_infrastructure(checks, "loopback.shutdown_wait", not thread.is_alive(),
                               timeout_seconds=2, timed_out=thread.is_alive(), thread_started=True)
    if server._costflow_serve_failure:
        failure = InfrastructureFailure("loopback.health", {"serve_failed": True})
        failure.receipt.update(server._costflow_serve_failure)
        failure.receipt["conditions"] = {"serve_failed": True}
        raise failure
    return dict(server._costflow_requests)


def guard_post_paging_configuration(current: dict, checks: dict) -> None:
    """After authorized notice handling, never admit a settings page as baseline.

    This finite image restriction persists through every ordinary guard, including
    a new process that opens a page after initial post-action observations. It
    performs no additional census, close, settings change or acknowledgment.
    """
    member = PureWindowsPath(r"C:\Windows\System32\SystemPropertiesPerformance.exe")
    clear = not any(w["visible"] and PureWindowsPath(current["processes"][str(w["pid"])]["path"]) == member
                    for w in current["windows"].values())
    require_infrastructure(checks, "guard.paging_configuration", clear)


def execute(context: dict, output: str, confirmation: str, *, provenance_only: bool = False,
            forbid_paging_configuration: bool = False, allow_preexisting_paging_notice: bool = False,
            baseline_context: dict | None = None) -> dict:
    candidate_context = context
    if baseline_context is not None:
        if (provenance_only or not allow_preexisting_paging_notice
                or context["freeze"].get("product_source") != PRODUCT_SOURCE
                or baseline_context["freeze"].get("product_source") != BASELINE_SOURCE
                or baseline_context["freeze"].get("source") != context["freeze"]["source"]
                or baseline_context.get("native_trust_required", False) != context.get("native_trust_required", False)):
            raise RuntimeError("One fixed source-bound 2.4.4 to 2.4.6 in-place profile required")
    if (type(provenance_only) is not bool or type(forbid_paging_configuration) is not bool
            or type(allow_preexisting_paging_notice) is not bool
            or forbid_paging_configuration and allow_preexisting_paging_notice
            or confirmation != CONFIRM or os.name != "nt"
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
              "provenance_checks": {}, "infrastructure_checks": {},
              "packaged_code_executed": False, "profile_accessed": False,
              "window_guard_policy": "stable-input-desktop; exact-preexisting-passive-roles; unknown-or-changed-block",
              "startup_attempts": [], "owned_process_bindings": [], "UI_scope": "silent-install-and-login-visibility-only",
              "interactive_flow_qualified": False}
    result["signature_policy"] = ("native-success-required" if context.get("native_trust_required", False)
                                  else "external-byte-bound-proof")
    if baseline_context is not None:
        result.update(schema=UPGRADE_SCHEMA, diagnostic_mode="historical-244-to-246-inplace",
                      baseline_product_source=BASELINE_SOURCE,
                      baseline_freeze_sha256=baseline_context["freeze_sha256"],
                      functional_inplace_upgrade_qualified=False,
                      upgrade_entry="ordinary-setup-same-install-directory",
                      shipping_update_now_executed=False)
    if forbid_paging_configuration:
        result["window_guard_policy"] += "; post-paging-acknowledgment configuration image always blocks"
    if allow_preexisting_paging_notice:
        result["window_guard_policy"] = "owned silent process wait; exact current GUI action target; unknown desktop windows untouched"
        result["background_input_policy"] = {"paging": "unqualified; no configuration UI operation", "paging_Invokes": 0,
            "global_input": False, "unknown_windows": "unqualified and untouched", "security_warning_absence_qualified": False}
    checks = result["infrastructure_checks"]
    failure_context = {"source": source, "scope": "parent-observation", "stage": "runtime", "samples": [],
                       "prior_snapshots": [], "comparison": None} if allow_preexisting_paging_notice else None

    def call(code, action, **observed):
        return infrastructure_check(checks, code, action, **observed)

    def require(code, condition, **observed):
        require_infrastructure(checks, code, condition, **observed)

    def windows():
        return visible_windows(checks)

    launched = []
    setup_stages = {}
    tracked = {}
    tracked_proofs = {}
    owned_handles = {}
    proved_login_windows = {}
    server = None
    step = "public_provenance"
    files = context["files"]
    ownership = root / "profile-ownership.json"
    challenge = uuid.uuid4().hex
    window_scope = "silent-install"

    def track(process, parent_pid=None):
        path = Path(process.exe()).resolve()
        paths = {files["setup"].resolve(): "setup", exe.resolve(): "image", (install / "Update.exe").resolve(): "updater"}
        require("process.track", path in paths, pid=process.pid, same_image=path in paths)
        if parent_pid is None:
            parent_pid = os.getpid()
            parent = psutil.Process(parent_pid)
            parent_binding = (parent.create_time(), Path(parent.exe()).resolve())
        else:
            require("process.parent", parent_pid in tracked, pid=parent_pid, owner_tracked=parent_pid in tracked)
            parent_binding = tracked[parent_pid]
        proof = context["proof"]["files"][paths[path]]
        launcher = next((child for child in reversed(launched) if child.pid == process.pid), None)
        require("app.distinct_cold" if launcher is not None and paths[path] == "image" else "process.track",
                process.pid not in owned_handles, pid=process.pid, identity_stable=process.pid not in owned_handles)
        require("process.ancestry", len(tracked) < 32, tracked_count=len(tracked), ancestry_depth=8)
        binding = call("process.track", lambda: hold_owned_handle(process.pid, path, launcher))
        try:
            tracked[process.pid] = bind_owned_process(psutil, process, path, proof, parent_pid, parent_binding, checks)
            tracked_proofs[process.pid] = proof
            owned_handles[process.pid] = binding
            result["owned_process_bindings"].append({"pid": process.pid, "created": tracked[process.pid][0],
                "native_creation_filetime": binding["identity"]["creation"], "path": str(path),
                "sha256": proof["sha256"], "bytes": proof["bytes"], "parent_pid": parent_pid,
                "parent_created": parent_binding[0], "parent_path": str(parent_binding[1]),
                "native_handle_bound": True, "launcher_handle_bound": launcher is not None,
                "handle_closed": False})
        except Exception as primary:
            try:
                call("process.track", lambda: close_owned_handle(binding))
            except InfrastructureFailure as cleanup:
                record_observer_cleanup(primary, cleanup.receipt.get("observer_primitive", "owned.handle.close"))
            raise

    def verify_owned_processes():
        # Held process objects retain their PID/creation after ordinary exit.
        # Do not require an exited image query, or adopt a reused numeric PID.
        for pid, (created, path) in tuple(tracked.items()):
            binding = owned_handles[pid]
            def object_state(binding=binding):
                state = read_owned_handle(binding["api"], binding["handle"], include_image=False)
                observer_require("owned.handle.binding", state["pid"] == binding["identity"]["pid"]
                    and state["creation"] == binding["identity"]["creation"])
                return state
            if allow_preexisting_paging_notice:
                state = call("process.track", object_state)
                proof = tracked_proofs[pid]
                call("process.child_hash", lambda path=path, proof=proof: signatures._bound_file(path, proof["bytes"], proof["sha256"]))
                if state["exited"]:
                    continue
            try:
                call("process.track", lambda binding=binding: observer_require("owned.handle.binding",
                    read_owned_handle(binding["api"], binding["handle"]) == binding["identity"]))
                process = psutil.Process(pid)
                same = process.create_time() == created and Path(process.exe()).resolve() == path
                require("process.track", same, pid=pid, identity_stable=same)
                if not allow_preexisting_paging_notice:
                    proof = tracked_proofs[pid]
                    call("process.child_hash", lambda path=path, proof=proof: signatures._bound_file(path, proof["bytes"], proof["sha256"]))
                fresh = psutil.Process(pid)
                require("process.track", fresh.create_time() == created and Path(fresh.exe()).resolve() == path,
                        pid=pid, identity_stable=fresh.create_time() == created)
            except psutil.NoSuchProcess:
                if allow_preexisting_paging_notice:
                    require("process.track", call("process.track", object_state)["exited"], pid=pid)
                continue
            except InfrastructureFailure as exc:
                if (allow_preexisting_paging_notice and exc.receipt.get("observer_primitive") == "owned.handle.image"
                        and call("process.track", object_state)["exited"]):
                    continue
                raise

    def refresh_children():
        verify_owned_processes()
        # Discover only exact proved descendants; unclassified owned children stop.
        for _ in range(8):
            added = False
            inventory_count = 0
            for process in psutil.process_iter(["pid", "ppid", "exe", "create_time"]):
                inventory_count += 1
                require("process.ancestry", inventory_count <= 512, tracked_count=len(tracked), ancestry_depth=8)
                if process.pid in tracked or process.info["ppid"] not in tracked:
                    continue
                require("process.track", isinstance(process.info["exe"], str) and bool(process.info["exe"]), pid=process.pid, same_image=False)
                path = Path(process.info["exe"]).resolve()
                require("process.track", path in {exe.resolve(), (install / "Update.exe").resolve()},
                        pid=process.pid, same_image=path in {exe.resolve(), (install / "Update.exe").resolve()})
                parent_created, _ = tracked[process.info["ppid"]]
                parent = psutil.Process(process.info["ppid"])
                same_birth = parent.create_time() == parent_created
                same_image = Path(parent.exe()).resolve() == tracked[parent.pid][1]
                require("process.parent", same_birth and same_image, same_birth=same_birth, same_image=same_image,
                        pid=parent.pid)
                require("process.child_birth", process.info["create_time"] >= parent_created,
                        birth_order_valid=process.info["create_time"] >= parent_created, pid=process.pid)
                role = "image" if path == exe.resolve() else "updater"
                call("process.child_hash", lambda path=path, role=role: signatures._bound_file(
                    path, context["proof"]["files"][role]["bytes"], context["proof"]["files"][role]["sha256"]))
                track(process, parent_pid=process.info["ppid"])
                added = True
            if not added:
                return
        require("process.ancestry", False, ancestry_depth=8, tracked_count=len(tracked))

    def guard(*, discover=False):
        if allow_preexisting_paging_notice:
            # This is a no-input wait. Whole-desktop stability grants no useful
            # permission here; unknown windows remain unqualified and untouched.
            call("guard.children", refresh_children if discover else verify_owned_processes,
                 tracked_count=len(tracked))
            if server is not None:
                loopback_health(server, checks)
            return
        default_desktop(checks)
        caller = call("guard.session", lambda: desktop_context())
        require("guard.session", caller.get("session_query_succeeded") is True and all(caller.get(k) is True for k in
                ("station_available", "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default")), **caller)
        call("guard.children", refresh_children, tracked_count=len(tracked))
        current = call("guard.windows", lambda: observe_windows(checks, source, direct_baseline=True, failure_context=failure_context)
                       if allow_preexisting_paging_notice else observe_windows(checks, source))
        result["window_observation"] = current
        if forbid_paging_configuration:
            guard_post_paging_configuration(current, checks)
        require("guard.session", current["session_id"] == local_process_session(os.getpid()),
                session_id=current["session_id"])
        product_windows = guard_window_scope(current, baseline_windows, window_scope, tracked, exe.resolve(),
                                             context["proof"]["files"]["image"]["sha256"], checks,
                                             allow_preexisting_paging_notice=allow_preexisting_paging_notice,
                                             failure_context=failure_context)
        if server is not None:
            loopback_health(server, checks)
        guard_owned_window_kinds(current, product_windows, proved_login_windows, checks)

    def start_owned(argv, cwd, code):
        witness = {"method": "subprocess.Popen", "shell": False, "argv": argv, "cwd": str(cwd),
                   "window_scope": window_scope, "started": False, "creationflags": 0,
                   "startupinfo": "default", "stdin": "DEVNULL", "stdout": "DEVNULL", "stderr": "DEVNULL"}
        result["startup_attempts"].append(witness)
        child = call(code, lambda: subprocess.Popen(argv, shell=False, cwd=cwd, env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL), launched=False)
        witness.update(started=True, pid=child.pid)
        return child

    def setup_poll(process, code, phase):
        value = call(code, process.poll, pid=process.pid)
        row = result["steps"].get(setup_stages.get(process), {})
        if row.get("pid") == process.pid:
            if value is None:
                row["process_status"] = {"state": "running", "observed_at": phase}
            elif type(value) is int:
                row.setdefault("process_exit_observation", {"exit_code": value, "observed_at": phase,
                    "before_forced_cleanup": result.get("forced_cleanup") is not True})
                row["process_status"] = {"state": "exited", "observed_at": phase, "exit_code": value}
        return value

    def wait_exit(process, timeout):
        deadline = time.monotonic() + timeout
        while setup_poll(process, "setup.poll", "setup-wait") is None:
            guard()
            require("setup.timeout", time.monotonic() < deadline, timeout_seconds=timeout,
                    timed_out=time.monotonic() >= deadline)
            time.sleep(0.2)
        guard()
        require("setup.exit", process.returncode == 0, exit_code=process.returncode, timeout_seconds=timeout,
                timed_out=False)

    candidate_owners = {}

    def action_target(hwnd, pid, deadline=None):
        if not allow_preexisting_paging_notice:
            return None
        require("app.close_owner", pid in tracked and tracked[pid][1] == exe.resolve(),
                owner_tracked=pid in tracked, hwnd=hwnd, pid=pid)
        if deadline is not None:
            require("app.login_timeout", deadline - time.monotonic() >= 20, timeout_seconds=90,
                    timed_out=deadline - time.monotonic() < 20)
        binding, proof = owned_handles[pid], tracked_proofs[pid]
        require("process.track", read_owned_handle(binding["api"], binding["handle"]) == binding["identity"], pid=pid)
        target = {"hwnd": hwnd, "pid": pid, "created": tracked[pid][0], "path": str(tracked[pid][1]),
                  "bytes": proof["bytes"], "sha256": proof["sha256"],
                  "native_creation_filetime": binding["identity"]["creation"]}
        value = call("guard.passive", lambda: run_json(*observation_command(source, direct_baseline=True),
                     role="observation", timeout=15, gui_target=target))
        native = value.get("native_binding")
        require("guard.passive", valid_gui_binding(value, source, target, runtime=True), hwnd=hwnd, pid=pid)
        result["last_target_observer_runtime"] = value["observer_runtime"]
        result["last_target_root_facts"] = value["target_root_facts"]
        result["last_target_nonmodal_diagnostics"] = value["target_nonmodal_diagnostics"]
        return tuple(native)

    def close_owned(process, selected):
        from ctypes import wintypes

        hwnd = selected["hwnd"]
        guard()
        user32 = call("app.close_api", lambda: ctypes.WinDLL("user32", use_last_error=True))
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        if allow_preexisting_paging_notice:
            # Ownership is insufficient: refresh this exact expected login
            # control after any intervening profile read, before WM_CLOSE.
            action_target(hwnd, process.pid)
            property_value = call("app.property", lambda: run_json("winapp", "ui", "get-property",
                selected["selector"], "-w", str(hwnd), "--json"), hwnd=hwnd, phase="before-owned-close")
            action_target(hwnd, process.pid)
            element = property_value.get("element", {})
            same_id = property_value.get("elementId") == selected["selector"]
            visible = isinstance(element, dict) and visible_element(element)
            expected_type = isinstance(element, dict) and element.get("type") == selected["type"]
            not_password = isinstance(element, dict) and element.get("isPassword") is not True
            require("app.close_owner", same_id and visible and expected_type and not_password,
                    element_id_matches=same_id, visible_control=visible, type_matches=expected_type,
                    nonpassword_control=not_password, phase="before-owned-close")
            value = call("app.value", lambda: run_json("winapp", "ui", "get-value", selected["selector"],
                "-w", str(hwnd), "--json"), hwnd=hwnd, phase="before-owned-close")
            same_value_id = value.get("elementId") == selected["selector"]
            username_matches = value.get("text") == acceptance.USERNAME
            require("app.close_owner", same_value_id and username_matches,
                    element_id_matches=same_value_id, username_matches=username_matches, phase="before-owned-close")
        native_binding = action_target(hwnd, process.pid)
        proved = proved_login_windows.get(process.pid) == hwnd
        same_pid = native_binding is not None if allow_preexisting_paging_notice else windows().get(hwnd) == process.pid
        require("app.close_owner", proved and same_pid, expected_hwnd=proved, same_pid=same_pid, hwnd=hwnd,
                pid=process.pid)
        if allow_preexisting_paging_notice:
            default_desktop(checks)
            caller = call("guard.session", lambda: desktop_context())
            require("guard.session", caller.get("session_query_succeeded") is True and
                caller.get("session_id") == local_process_session(process.pid) == local_process_session(os.getpid()) and
                local_session_active(caller.get("session_id")) is True and all(caller.get(k) is True for k in
                ("station_available", "station_is_winsta0", "thread_desktop_available", "thread_desktop_is_default")), **caller)
            current = call("app.close_owner", lambda: gui_target_native_identity(hwnd, process.pid,
                tracked[process.pid], tracked_proofs[process.pid], owned_handles[process.pid], checks))
            require("app.close_owner", current == native_binding, identity_stable=current == native_binding,
                    hwnd=hwnd, pid=process.pid)
        posted = call("app.close_message", lambda: bool(user32.PostMessageW(hwnd, 0x0010, 0, 0)),
                      expected_hwnd=True, hwnd=hwnd, pid=process.pid)
        error = 0 if posted else win32_error()
        require("app.close_message", posted, expected_hwnd=True, hwnd=hwnd, pid=process.pid, win32_error=error)
        deadline = time.monotonic() + 30
        while call("app.close_status", process.is_running, pid=process.pid):
            try:
                if call("app.close_status", process.status, pid=process.pid) == psutil.STATUS_ZOMBIE:
                    break
            except InfrastructureFailure as exc:
                if exc.receipt["exception_kind"] == "NoSuchProcess":
                    break
                raise
            guard()
            require("app.close_timeout", time.monotonic() < deadline, pid=process.pid, timeout_seconds=30,
                    timed_out=time.monotonic() >= deadline)
            time.sleep(0.2)

    def cold_probe(seed=False):
        value = run_json(sys.executable, str(Path(__file__).resolve()), "--probe", "seed" if seed else "read",
                         "--data", str(data), "--source-commit", source["commit"], "--source-tree", source["tree"],
                         "--ownership", str(ownership), "--ownership-sha256", ownership_sha256, role="probe")
        require("dpapi.receipt",
                value.get("dpapi_default_protector") is True and value.get("settings_preserved") is True)
        return value

    def login_owner(timeout=90, launch=None):
        deadline = time.monotonic() + timeout
        value_reads = 0

        def remaining():
            left = deadline - time.monotonic()
            require("app.login_timeout", left > 0, timeout_seconds=timeout, timed_out=left <= 0)
            return min(30, max(1, math.ceil(left)))

        def read_value(selector, owner_hwnd):
            nonlocal value_reads
            value_reads += 1
            require("app.value_budget", value_reads <= 64, value_reads=value_reads)
            action_target(owner_hwnd, candidate_owners[owner_hwnd], deadline) if allow_preexisting_paging_notice else None
            value = call("app.value", lambda: run_json("winapp", "ui", "get-value", selector,
                        "-w", str(owner_hwnd), "--json", timeout=remaining()), hwnd=owner_hwnd, value_reads=value_reads)
            action_target(owner_hwnd, candidate_owners[owner_hwnd], deadline) if allow_preexisting_paging_notice else None
            return value

        while time.monotonic() < deadline:
            guard(discover=True)
            if launch is not None:
                exit_code = call("app.launcher_exit", launch.poll, pid=launch.pid)
                require("app.launcher_exit", exit_code in (None, 0), exit_code=exit_code, pid=launch.pid)
            matches = []
            for hwnd, pid in (owned_visible_windows(tracked, exe.resolve(), checks) if allow_preexisting_paging_notice else windows()).items():
                if pid not in tracked or tracked[pid][1] != exe.resolve() or window_kind(hwnd, checks) != "login-candidate":
                    continue
                candidate_owners[hwnd] = pid
                action_target(hwnd, pid, deadline)
                tree = call("app.inspect", lambda hwnd=hwnd: run_json("winapp", "ui", "inspect", "-w", str(hwnd),
                            "--depth", "12", "--json", timeout=remaining()), hwnd=hwnd, pid=pid)
                action_target(hwnd, pid, deadline)
                try:
                    selected = call("app.select", lambda tree=tree: select_username(tree, read_value, checks), hwnd=hwnd, pid=pid)
                except LookupError:
                    continue
                require("app.hwnd", selected["hwnd"] == hwnd, expected_hwnd=selected["hwnd"] == hwnd, hwnd=hwnd)
                matches.append((call("app.identity", lambda pid=pid: psutil.Process(pid), pid=pid), selected))
            require("app.unique_login", len(matches) <= 1, match_count=len(matches))
            if len(matches) == 1:
                process, selected = matches[0]
                proved_login_windows[process.pid] = selected["hwnd"]
                return process, selected
            time.sleep(0.2)
        require("app.login_timeout", False, timeout_seconds=timeout, timed_out=True, match_count=0)

    def wait_no_apps():
        guard()
        deadline = time.monotonic() + 30
        while call("app.no_processes", lambda: any(p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve()
                   for p in psutil.process_iter(["exe"]))):
            guard()
            require("app.exit_timeout", time.monotonic() < deadline, timeout_seconds=30,
                    timed_out=time.monotonic() >= deadline)
            time.sleep(0.2)

    install = root / "install"
    exe = install / "current/CostFlow.exe"
    try:
        step = "probe_controller_identity"
        identity = call("controller.identity", python_ownership)
        call("controller.ownership", lambda: ownership.write_text(json.dumps({"source": source, "parent_pid": os.getpid(),
             "data": str(data), "challenge": challenge, "python_identity": identity})))
        ownership_sha256 = call("controller.ownership", lambda: acceptance.digest(ownership))
        step = "public_provenance"
        proof = context["proof"]
        if baseline_context is None:
            verify_public_provenance(context, root, result)
        else:
            result["version_provenance"] = {}
            for version, selected_context in (("2.4.4", baseline_context), ("2.4.6", candidate_context)):
                stage_root = root / ("public-" + version)
                stage_root.mkdir()
                observed = {"steps": {}, "provenance_checks": {}}
                result["version_provenance"][version] = observed
                verify_public_provenance(selected_context, stage_root, observed)
            context = baseline_context
            files, proof = context["files"], context["proof"]
        if provenance_only:
            result["passed"] = True
            return result
        step = "desktop_preparation"
        default_desktop(checks)
        if allow_preexisting_paging_notice:
            result["steps"]["passive_baseline_precheck"] = {"performed": False,
                "reason": "no-input-wait-does-not-admit-desktop-windows",
                "security_warning_absence_qualified": False}
            result["steps"]["silent_install_wait_contract"] = {
                "input_sent": False, "global_window_stability_required": False,
                "unknown_windows_operated": False, "security_warning_absence_qualified": False}
            guard()
        else:
            baseline_windows = call("baseline.capture", lambda: observe_windows(checks, source, direct_baseline=True, failure_context=failure_context)
                                    if allow_preexisting_paging_notice else observe_windows(checks, source))
            result["baseline_window_observation"] = baseline_windows
            guard()
            result["steps"]["passive_baseline_precheck"] = {"passed": True, "before_setup": True,
                "visible_windows": sum(w["visible"] for w in baseline_windows["windows"].values()),
                "roles": sorted(passive.background_role(baseline_windows, baseline_windows, w, operation_scope="silent-install",
                                allow_preexisting_paging_notice=allow_preexisting_paging_notice)
                                for w in baseline_windows["windows"].values() if w["visible"])}
        step = "dpapi_cold_persistence"
        result["profile_accessed"] = True
        result["steps"][step] = {"writer": None, "reader": None}
        writer = call("dpapi.seed", lambda: cold_probe(seed=True))
        result["steps"][step]["writer"] = writer
        reader = call("dpapi.read", cold_probe)
        result["steps"][step]["reader"] = reader
        require("dpapi.distinct", writer["pid"] != reader["pid"] and
                writer["cache_canonical_hash"] == reader["cache_canonical_hash"], writer_pid=writer["pid"],
                reader_pid=reader["pid"], hash_matches=writer["cache_canonical_hash"] == reader["cache_canonical_hash"])
        result["steps"][step] = {"writer": writer, "reader": reader}
        step = "loopback_preparation"
        payloads = call("loopback.payload", lambda: loopback_payloads(files["full"],
                                        context["freeze"]["assets"]["full"]["sha256"],
                                        **({"version": "2.4.4"} if baseline_context is not None else {})))
        server = call("loopback.bind", lambda: loopback_server(payloads))
        call("loopback.start", lambda: start_loopback(server), bound_loopback=server.server_address[0] == "127.0.0.1")
        call("loopback.selfcheck", lambda: loopback_selfcheck(server, payloads, checks), bound_loopback=True)
        env = {**environment(), "COSTFLOW_MANIFEST_URL": f"http://127.0.0.1:{server.server_port}/manifest.json"}
        def install_ordinary(version):
            nonlocal window_scope
            window_scope = "silent-install"
            call("setup.hash", lambda: signatures._bound_file(files["setup"], proof["files"]["setup"]["bytes"],
                                                              proof["files"]["setup"]["sha256"]))
            guard()
            setup = start_owned([str(files["setup"]), "--silent", "--installto", str(install),
                                 "--log", str(root / (step + ".log"))], root, "setup.start")
            launched.append(setup)
            result["packaged_code_executed"] = True
            result["steps"][step] = {"started": True, "pid": setup.pid, "completed": False}
            setup_stages[setup] = step
            call("setup.identity", lambda: track(psutil.Process(setup.pid)), pid=setup.pid, launched=True)
            wait_exit(setup, 180)
            result["steps"][step]["exit_code"] = setup.returncode
            call("install.image", lambda: signatures._bound_file(exe, proof["files"]["image"]["bytes"], proof["files"]["image"]["sha256"]))
            call("install.updater", lambda: signatures._bound_file(install / "Update.exe", proof["files"]["updater"]["bytes"],
                                                                   proof["files"]["updater"]["sha256"]))
            call("install.version", lambda: installed_version(install / "current/sq.version", checks, **({"version": version} if version != "2.4.6" else {})),
                 file_available=(install / "current/sq.version").is_file())
            window_scope = "login-visibility"
            auto = call("install.auto_scan", lambda: [p for p in psutil.process_iter(["name", "exe"])
                        if p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve()])
            if auto:
                process, selected = login_owner()
                close_owned(process, selected)
                wait_no_apps()
            result["steps"][step].update(installed_version=version, auto_launch_count=len(auto),
                                       image_sha256=proof["files"]["image"]["sha256"], completed=True)

        def cold_launches(cold_count):
            result["steps"][step] = []
            for _ in range(cold_count):
                app_count = call("app.no_processes", lambda: sum(bool(p.info["exe"] and Path(p.info["exe"]).resolve() == exe.resolve())
                                 for p in psutil.process_iter(["exe"])))
                require("app.before_launch", app_count == 0, app_count=app_count)
                call("app.hash_before", lambda: signatures._bound_file(exe, proof["files"]["image"]["bytes"], proof["files"]["image"]["sha256"]))
                guard()
                app = start_owned([str(exe)], exe.parent, "app.start")
                launched.append(app)
                witness = {"launcher_pid": app.pid, "completed": False}
                result["steps"][step].append(witness)
                launcher = call("app.identity", lambda app=app: psutil.Process(app.pid), pid=app.pid, launched=True)
                call("app.identity", lambda launcher=launcher: track(launcher), pid=app.pid, launched=True)
                process, selected = login_owner(launch=app)
                witness.update(pid=process.pid, created=call("app.birth", process.create_time, pid=process.pid), username_control=selected)
                guard()
                action_target(selected["hwnd"], process.pid)
                property_value = call("app.property", lambda selected=selected: run_json("winapp", "ui", "get-property", selected["selector"],
                                      "-w", str(selected["hwnd"]), "--json"), hwnd=selected["hwnd"], pid=process.pid)
                action_target(selected["hwnd"], process.pid)
                same_id = property_value.get("elementId") == selected["selector"]
                require("app.property_binding", same_id, element_id_matches=same_id, hwnd=selected["hwnd"])
                element = property_value.get("element", {})
                mapped = isinstance(element, dict)
                require("app.visible_property", mapped and visible_element(element) and element.get("type") == selected["type"],
                        element_mapping=mapped, enabled=mapped and element.get("isEnabled") is True,
                        offscreen=mapped and element.get("isOffscreen") is True,
                        type_matches=mapped and element.get("type") == selected["type"], positive_dimensions=mapped and visible_element(element))
                witness.update(image_sha256=proof["files"]["image"]["sha256"], profile=call("app.profile", cold_probe),
                               visible_property_verified=True)
                require("dpapi.distinct", witness["profile"]["cache_canonical_hash"] == writer["cache_canonical_hash"],
                        hash_matches=witness["profile"]["cache_canonical_hash"] == writer["cache_canonical_hash"])
                close_owned(process, selected)
                wait_no_apps()
                call("app.hash_after", lambda: signatures._bound_file(exe, proof["files"]["image"]["bytes"], proof["files"]["image"]["sha256"]))
                witness["completed"] = True
            if cold_count == 2:
                require("app.distinct_cold", result["steps"][step][0]["pid"] != result["steps"][step][1]["pid"],
                        same_pid=result["steps"][step][0]["pid"] == result["steps"][step][1]["pid"])

        phases = (("2.4.6", context, "ordinary_setup_install", "two_cold_native_launches", 2),) if baseline_context is None else (
            ("2.4.4", baseline_context, "baseline_setup_install", "baseline_cold_native_launch", 1),
            ("2.4.6", candidate_context, "upgrade_setup_install", "post_upgrade_cold_native_launches", 2))
        for version, selected_context, setup_step, cold_step, cold_count in phases:
            if version == "2.4.6" and baseline_context is not None:
                step = "baseline_exit_before_upgrade"
                guard(discover=True)
                wait_no_apps()
                # Retire only measured-exited kernel objects before their image
                # path is replaced. The baseline identity remains in evidence.
                for pid, binding in tuple(owned_handles.items()):
                    state = call("process.track", lambda binding=binding: read_owned_handle(
                        binding["api"], binding["handle"], include_image=False))
                    require("process.track", state["pid"] == binding["identity"]["pid"]
                            and state["creation"] == binding["identity"]["creation"] and state["exited"] is True,
                            pid=pid, identity_stable=state["creation"] == binding["identity"]["creation"])
                    call("cleanup.identity", lambda binding=binding: close_owned_handle(binding))
                    for row in result["owned_process_bindings"]:
                        if row["pid"] == pid and row["native_creation_filetime"] == state["creation"]:
                            row["handle_closed"] = True
                    del owned_handles[pid], tracked[pid], tracked_proofs[pid]
                proved_login_windows.clear()
                candidate_owners.clear()
                result["steps"][step] = {"completed": True, "all_baseline_owned_objects_exited": True,
                                         "same_install_directory": True, "profile_reseeded": False}
            context = selected_context
            files, proof = context["files"], context["proof"]
            step = setup_step
            install_ordinary(version)
            if selected_context.get("native_trust_required", False):
                step = "baseline_installed_native_trust" if version == "2.4.4" else "upgrade_installed_native_trust"
                observed = result["steps"][step] = {"checks": {}, "files": {},
                    "policy": "cache-only-no-revocation", "temporary_root_scope": True,
                    "outside_runner_trust_qualified": False}
                for role, path in (("image", exe), ("updater", install / "Update.exe")):
                    observed["files"][role] = assess(path, proof["files"][role], proof,
                        checks=observed["checks"], role=role, native_trust_required=True)
            if baseline_context is not None and version == "2.4.6":
                step = "upgrade_loopback_switch"
                payloads.update(call("loopback.payload", lambda files=files, context=context: loopback_payloads(files["full"],
                    context["freeze"]["assets"]["full"]["sha256"])))
                call("loopback.selfcheck", lambda: loopback_selfcheck(server, payloads, checks), bound_loopback=True)
                result["steps"][step] = {"completed": True, "version": version}
            step = cold_step
            cold_launches(cold_count)
        result["passed"] = True
    except Exception as exc:
        if allow_preexisting_paging_notice and step in {"ordinary_setup_install", "baseline_setup_install", "upgrade_setup_install"} and isinstance(exc, InfrastructureFailure) and exc.receipt.get("infrastructure_code") == "setup.timeout":
            result["steps"][step]["wait_status"] = "blocked-timeout"
            result["steps"][step]["blocking_reason"] = "unmeasured-no-input-wait"
        result["failure"] = {"step": step, "type": type(exc).__name__}
        if isinstance(exc, (ProvenanceFailure, HistoricalChildFailure, InfrastructureFailure)):
            result["failure"].update(exc.receipt)
    finally:
        if server is not None:
            try:
                result["loopback_requests"] = call("loopback.shutdown", lambda: stop_loopback(server, checks))
            except InfrastructureFailure as exc:
                result["passed"] = False
                result["cleanup_complete"] = False
                if result["failure"] is None:
                    result["failure"] = {"step": "loopback_cleanup", "type": type(exc).__name__, **exc.receipt}
        # Failure cleanup touches only exact tracked task-owned process identities.
        for child in launched:
            try:
                alive = setup_poll(child, "cleanup.poll", "cleanup-poll") is None
                if alive and child.pid not in tracked:
                    require("cleanup.untracked", False, pid=child.pid, launched=True, ownership_verified=False)
            except InfrastructureFailure as exc:
                result["cleanup_complete"] = False
                result["passed"] = False
                if result["failure"] is None:
                    result["failure"] = {"step": "cleanup_untracked", "type": type(exc).__name__, **exc.receipt}
        for pid, (created, path) in tracked.items():
            try:
                process = psutil.Process(pid)
                same_birth, same_image = process.create_time() == created, Path(process.exe()).resolve() == path
                require("cleanup.identity", same_birth and same_image, pid=pid, same_birth=same_birth, same_image=same_image)
                proof = tracked_proofs[pid]
                call("process.child_hash", lambda path=path, proof=proof: signatures._bound_file(path, proof["bytes"], proof["sha256"]))
                fresh = psutil.Process(pid)
                require("cleanup.identity", fresh.create_time() == created and Path(fresh.exe()).resolve() == path,
                        pid=pid, same_birth=fresh.create_time() == created, same_image=Path(fresh.exe()).resolve() == path)
                result["passed"] = False
                result["forced_cleanup"] = True
                if result["failure"] is None:
                    failure = InfrastructureFailure("cleanup.leftover", {"pid": pid, "ownership_verified": True})
                    result["failure"] = {"step": "leftover_owned_process", "type": type(failure).__name__, **failure.receipt}
                call("cleanup.terminate", lambda process=process: process.terminate(), pid=pid, ownership_verified=True)
                call("cleanup.terminate", lambda process=process: process.wait(timeout=5), pid=pid, timeout_seconds=5)
            except psutil.NoSuchProcess:
                pass
            except (psutil.Error, OSError, InfrastructureFailure) as exc:
                result["cleanup_complete"] = False
                result["passed"] = False
                failure = exc if isinstance(exc, InfrastructureFailure) else InfrastructureFailure("cleanup.identity", {"pid": pid}, exc)
                checks["cleanup.identity"] = {"state": "failed", **failure.receipt}
                if result["failure"] is None:
                    result["failure"] = {"step": "cleanup_access", "type": type(exc).__name__, **failure.receipt}
        for binding in owned_handles.values():
            try:
                call("cleanup.identity", lambda binding=binding: close_owned_handle(binding))
                for row in result["owned_process_bindings"]:
                    if row["pid"] == binding["identity"]["pid"]:
                        row["handle_closed"] = True
            except InfrastructureFailure as exc:
                result["cleanup_complete"] = False
                result["passed"] = False
                if result["failure"] is None:
                    result["failure"] = {"step": "owned_handle_close", "type": type(exc).__name__, **exc.receipt}
        try:
            call("source.after", lambda: cloud_dev.check_source(**source))
        except InfrastructureFailure as exc:
            result["passed"] = False
            result["source_verified_after"] = False
            if result["failure"] is None:
                result["failure"] = {"step": "source_readback", "type": type(exc).__name__, **exc.receipt}
        if result["failure"] is not None and failure_context is not None:
            attach_failure_observation(result, failure_context)
        if baseline_context is not None:
            if candidate_context.get("native_trust_required", False):
                # The Root supervisor must also prove final owned cleanup and its
                # observer's terminal result. This body cannot qualify that lease.
                result["native_functional_body_passed"] = result["passed"] is True
                result["root_scope_finalization"] = "pending-supervisor"
                result["functional_inplace_upgrade_qualified"] = False
            else:
                result["functional_inplace_upgrade_qualified"] = result["passed"] is True
        encoded = (json.dumps(result, sort_keys=True) + "\n").encode()
        if len(encoded) > MAX_RECEIPT:
            raise RuntimeError("Historical diagnostic receipt exceeds 1MiB")
        (evidence / "receipt.json").write_bytes(encoded)
    return result


def public_failure_summary(failure) -> dict | None:
    """Fixed diagnostic fields only; ephemeral VM details stay in private receipts."""
    if failure is None:
        return None
    if not isinstance(failure, dict):
        return {"exception_kind": "other"}
    allowed = {
        "step": {"probe_controller_identity", "public_provenance", "desktop_preparation",
                 "dpapi_cold_persistence", "loopback_preparation", "ordinary_setup_install",
                 "baseline_setup_install", "upgrade_setup_install", "baseline_cold_native_launch",
                 "baseline_installed_native_trust", "upgrade_installed_native_trust",
                 "baseline_exit_before_upgrade", "upgrade_loopback_switch", "post_upgrade_cold_native_launches",
                 "two_cold_native_launches", "loopback_cleanup", "cleanup_untracked",
                 "leftover_owned_process", "cleanup_access", "source_readback"},
        "type": PROBE_EXCEPTION_KINDS | {"InfrastructureFailure", "HistoricalChildFailure",
                                        "ObserverPrimitiveFailure", "ProvenanceFailure"},
        "exception_kind": PROBE_EXCEPTION_KINDS,
        "infrastructure_code": INFRA_CODES,
        "diagnostic_code": CHILD_CODES,
        "code": PROVENANCE_CODES | signatures.CMS_ERROR_CODES | signatures.PE_ERROR_CODES,
        "observer_primitive": OBSERVER_PRIMITIVES,
        "observer_stage": OBSERVER_STAGES,
        "output_measurement_primitive": OBSERVER_PRIMITIVES,
        "observer_cleanup_primitive": OBSERVER_PRIMITIVES,
        "barrier_cleanup_primitive": OBSERVER_PRIMITIVES,
    }
    safe = {key: value for key, value in failure.items()
            if key in allowed and isinstance(value, str) and value in allowed[key]}
    child = failure.get("child_process")
    if isinstance(child, dict):
        for key in ("observer_primitive", "observer_stage", "output_measurement_primitive",
                    "observer_cleanup_primitive", "barrier_cleanup_primitive"):
            value = child.get(key)
            if key not in safe and isinstance(value, str) and value in allowed[key]:
                safe[key] = value
        for key in ("timed_out", "worker_reaped", "output_measured"):
            if type(child.get(key)) is bool:
                safe[key] = child[key]
    return safe or {"exception_kind": "other"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--freeze-sha256")
    parser.add_argument("--baseline-freeze", type=Path)
    parser.add_argument("--baseline-freeze-sha256")
    parser.add_argument("--native-trust-required", action="store_true")
    parser.add_argument("--acquired", type=Path)
    parser.add_argument("--output")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--provenance-only", action="store_true")
    parser.add_argument("--observe-preexisting-paging-notice", action="store_true")
    parser.add_argument("--repository-fixture", type=Path)
    parser.add_argument("--fixture-commit")
    parser.add_argument("--fixture-tree")
    parser.add_argument("--fixture-blob")
    parser.add_argument("--fixture-sha256")
    parser.add_argument("--fixture-baseline-freeze-sha256")
    parser.add_argument("--fixture-baseline-proof-sha256")
    parser.add_argument("--fixture-baseline-canonical-sha256")
    parser.add_argument("--fixture-native-input-sha256")
    parser.add_argument("--fixture-baseline-native-input-sha256")
    parser.add_argument("--acquisition-sha256")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--probe", choices=("seed", "read"))
    parser.add_argument("--data", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--ownership", type=Path)
    parser.add_argument("--ownership-sha256")
    parser.add_argument("--observe-windows", action="store_true")
    parser.add_argument("--observe-direct-baseline", action="store_true")
    parser.add_argument("--observer-launch-selfcheck", action="store_true")
    parser.add_argument("--window-snapshot-diagnostic", action="store_true")
    parser.add_argument("--targeted-windows-diagnostic", action="store_true")
    parser.add_argument("--targeted-windows-worker", action="store_true")
    parser.add_argument("--observer-selfcheck-worker", action="store_true")
    args = parser.parse_args()
    if args.native_trust_required and (not args.baseline_freeze or not args.apply
            or args.repository_fixture or args.provenance_only):
        parser.error("Native trust input is separate from external-proof fixtures and requires the fixed applied upgrade")
    baseline_pin_values = (args.fixture_baseline_freeze_sha256, args.fixture_baseline_proof_sha256,
                           args.fixture_baseline_canonical_sha256)
    native_pin_values = (args.fixture_baseline_freeze_sha256, args.fixture_native_input_sha256,
                         args.fixture_baseline_native_input_sha256)
    native_fixture = bool(args.fixture_native_input_sha256 or args.fixture_baseline_native_input_sha256)
    if native_fixture and (not all(native_pin_values) or not args.repository_fixture
            or args.fixture_baseline_proof_sha256 or args.fixture_baseline_canonical_sha256):
        parser.error("Three native fixture pins require only the separate five-JSON repository fixture boundary")
    if not native_fixture and any(baseline_pin_values) and (not all(baseline_pin_values) or not args.repository_fixture):
        parser.error("Three baseline fixture pins require the separate repository fixture boundary")
    if bool(args.baseline_freeze) != bool(args.baseline_freeze_sha256):
        parser.error("The fixed 2.4.4 baseline freeze and exact SHA are a pair")
    if args.baseline_freeze and (not args.apply or not args.observe_preexisting_paging_notice
            or args.provenance_only or args.probe or args.repository_fixture or args.data
            or args.observe_windows or args.observe_direct_baseline or args.targeted_windows_diagnostic
            or args.targeted_windows_worker or args.window_snapshot_diagnostic
            or args.observer_launch_selfcheck or args.observer_selfcheck_worker):
        parser.error("The fixed in-place upgrade requires only applied source-bound historical inputs")
    if args.observe_preexisting_paging_notice and (not args.apply or args.provenance_only
            or args.probe or args.repository_fixture or args.observe_windows or args.observe_direct_baseline
            or args.targeted_windows_diagnostic or args.targeted_windows_worker
            or args.window_snapshot_diagnostic or args.observer_launch_selfcheck or args.observer_selfcheck_worker):
        parser.error("Read-only paging baseline is separate from probes and requires applied historical mode")
    if args.targeted_windows_diagnostic or args.targeted_windows_worker:
        worker = args.targeted_windows_worker
        allowed = {"targeted_windows_worker" if worker else "targeted_windows_diagnostic", "source_commit", "source_tree"}
        if not worker:
            allowed.add("output")
        if (any(value for name, value in vars(args).items() if name not in allowed)
                or not worker and not args.output or os.name != "nt"
                or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Windows"
                or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
            parser.error("Targeted read-only Windows capture is separate from assets/profile/product execution")
        source = {"commit": args.source_commit, "tree": args.source_tree}
        if worker:
            print(json.dumps(execute_targeted_observer(source)))  # Only the private owned pipe receives this.
            return 0
        value = targeted_window_diagnostic(source, args.output)
        print(json.dumps({"collection_complete": value["collection_complete"], "product_executed": False,
                          "release_qualified": False}))
        return 0 if value["collection_complete"] else 1
    if args.window_snapshot_diagnostic:
        allowed = {"window_snapshot_diagnostic", "source_commit", "source_tree", "output"}
        if (any(value for name, value in vars(args).items() if name not in allowed)
                or not args.output or os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_OS") != "Windows" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
            parser.error("One hosted Windows snapshot capture is separate from product execution")
        source = {"commit": args.source_commit, "tree": args.source_tree}
        value = window_snapshot_diagnostic(source, args.output)
        print(json.dumps({"passed": value["passed"], "failure": public_failure_summary(value["failure"]),
                          "release_qualified": False}))
        return 0 if value["passed"] else 1
    if args.observer_launch_selfcheck:
        allowed = {"observer_launch_selfcheck", "source_commit", "source_tree", "output"}
        if (any(value for name, value in vars(args).items() if name not in allowed)
                or not args.output or os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_OS") != "Windows" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
            parser.error("One hosted Windows launch selfcheck is separate from product execution")
        source = {"commit": args.source_commit, "tree": args.source_tree}
        value = observer_launch_selfcheck(source, args.output)
        print(json.dumps({"passed": value["passed"], "failure": public_failure_summary(value["failure"]),
                          "release_qualified": False}))
        return 0 if value["passed"] else 1
    if args.observe_windows or args.observer_selfcheck_worker or args.observe_direct_baseline:
        if args.observe_direct_baseline:
            allowed = {"observe_direct_baseline", "source_commit", "source_tree"}
            if (any(value for name, value in vars(args).items() if name not in allowed)
                    or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Windows"
                    or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"):
                parser.error("Fixed direct baseline worker accepts only its source identity")
        if args.observer_selfcheck_worker:
            allowed = {"observer_selfcheck_worker", "source_commit", "source_tree"}
            if any(value for name, value in vars(args).items() if name not in allowed):
                parser.error("Fixed selfcheck worker accepts only its source identity")
        if (args.apply or args.probe or args.freeze or args.acquired or args.repository_fixture or args.data
                or args.output or args.provenance_only or args.confirm or args.ownership or args.window_snapshot_diagnostic or os.name != "nt"
                or sum((args.observe_windows, args.observer_selfcheck_worker, args.observe_direct_baseline)) != 1):
            parser.error("Source-bound read-only Windows observation is separate from execution")
        source = {"commit": args.source_commit, "tree": args.source_tree}
        value = (execute_window_observer(source, selfcheck=True) if args.observer_selfcheck_worker else
                 execute_window_observer(source, direct_baseline=True) if args.observe_direct_baseline else execute_window_observer(source))
        print(json.dumps(value))
        return 1 if "failure" in value else 0
    if args.provenance_only and (not args.apply or args.probe or args.repository_fixture is not None):
        parser.error("Read-only provenance mode requires separate applied historical execution")
    if args.repository_fixture is not None:
        if args.apply or args.probe or args.freeze or args.acquired or not args.output:
            raise RuntimeError("Fixture preparation is separate from packaged execution")
        print(json.dumps(repository_fixture(args.repository_fixture, args.fixture_commit, args.fixture_tree,
                                           args.fixture_blob, args.fixture_sha256, args.freeze_sha256,
                                           args.acquisition_sha256,
                                           {"commit": args.source_commit, "tree": args.source_tree}, args.output,
                                           **({"baseline_pins": dict(zip(("baseline-freeze.json", "baseline-public-proof.json",
                                                "canonical-public-evidence-244.json"), baseline_pin_values, strict=True))}
                                              if all(baseline_pin_values) else {}),
                                           **({"native_input_pins": dict(zip(("baseline-freeze.json", "public-native-input.json",
                                                "baseline-public-native-input.json"), native_pin_values, strict=True))}
                                              if native_fixture else {}))))
        return 0
    if args.probe:
        result = execute_probe(args)
        print(json.dumps(result))
        return 0 if result["passed"] else 1
    cloud_dev.check_python()
    cloud_dev.check_locks()
    if args.freeze is None or args.freeze_sha256 is None:
        parser.error("Exact historical freeze and SHA required")
    native_args = {"native_trust_required": True} if args.native_trust_required else {}
    context = validate(args.freeze, args.freeze_sha256, args.acquired, **native_args)
    baseline = (validate(args.baseline_freeze, args.baseline_freeze_sha256, args.acquired, version="2.4.4", **native_args)
                if args.baseline_freeze else None)
    cloud_dev.check_source(**context["freeze"]["source"])
    if not args.apply:
        print(json.dumps({"prepared": True, "executed": False, "schema": SCHEMA,
                          "current_candidate_qualified": False, "source": context["freeze"]["source"]}))
        return 0
    if not args.output:
        parser.error("Fresh diagnostic output required")
    result = execute(context, args.output, args.confirm, provenance_only=args.provenance_only,
                     allow_preexisting_paging_notice=args.observe_preexisting_paging_notice,
                     **({"baseline_context": baseline} if baseline is not None else {}))
    print(json.dumps({"passed": result["passed"], "diagnostic_mode": result["diagnostic_mode"],
                      "failure": public_failure_summary(result["failure"]), "current_candidate_qualified": False}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError):
        raise SystemExit("Historical Windows diagnostic blocked; no release gate satisfied") from None

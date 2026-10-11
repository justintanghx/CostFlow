"""Bounded real-app unsigned packaging preparation; never sign, install or publish."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.metadata
import json
import mmap
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costflow.services.package_content import package_content_digest  # noqa: E402
from scripts import build_full_setup as full_builder  # noqa: E402
from scripts import cloud_dev  # noqa: E402
from scripts import cloud_release_assets as acquisition  # noqa: E402
from scripts import cloud_velopack_fixture as mechanics  # noqa: E402
from scripts import release_226_feed as feed  # noqa: E402
from scripts import release_signing_preflight as signing  # noqa: E402

VERSION = "2.4.7-rc.1"
REF = "refs/heads/cloud/unsigned-product-activation-v5"
LIMITS = {"job_minutes": 40, "max_runs": 1, "max_attempts": 1,
          "pack_calls": 1, "patch_calls": 0, "payload_bytes": 1073741824,
          "package_total_bytes": 805306368, "source_archive_bytes": 134217728,
          "transport_bytes": 249561088, "upload_reserved_bytes": 251658240,
          "failure_receipt_bytes": 131072, "retention_days": 1,
          "pack_timeout_seconds": 600, "max_incremental_usd": 0}
FILES = mechanics.FILES - {"scripts/fixtures/VelopackPackagingFixture.cs"} | {
    "scripts/cloud_unsigned_product.py", "CostFlow.spec", "costflow/__init__.py",
    ".python-version", "requirements/cloud-locks.json"}
FALSE_FLAGS = {"release_qualified": False, "signed_qualified": False,
               "real_signing_qualified": False, "product_acceptance_qualified": False,
               "inno_full_setup_qualified": False, "installer_executed": False,
               "trust_store_changed": False, "key_operations_performed": False,
               "signing_allowed": False, "signing_intake_eligible": False,
               "production_changed": False}

# A distinct build-only diagnostic. The consumed production push allocation and
# verify_packet are unchanged; no enabled approval or signing receipt is forged.
DIAGNOSTIC_REF = "refs/heads/prep/unsigned-package-retention-20261010"
DIAGNOSTIC_WORKFLOW = ".github/workflows/native-minimum-diagnostic.yml"
DIAGNOSTIC_LIMITS = {"job_minutes": 40, "reserved_standard_units": 80,
                     "operation_seconds": 1800, "cleanup_seconds": 120,
                     "upload_seconds": 120, "artifact_readback_seconds": 240,
                     "artifact_cleanup_seconds": 60,
                     "post_seconds": 120, "setup_seconds": 480,
                     "build_self_test_seconds": 900, "package_seconds": 780,
                     "local_readback_seconds": 180, "log_bytes": 1048576,
                     "summary_bytes": 32768, "review_age_seconds": 3600}
ARTIFACT_RECEIPT_RESERVE = 131072
RETAINED_METADATA = {"experiment.json", "policy.json", "evidence/identity.json",
                     "evidence/unsigned-build.json", "evidence/self-test.txt",
                     "package-metadata/[Content_Types].xml"}

class ProductError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def failure_code(error: Exception) -> str:
    return error.code if isinstance(error, ProductError) else mechanics.failure_code(error)


def failure_result(error: Exception, diagnostics: dict | None = None) -> dict:
    result = {"schema": "costflow.unsigned_product_result.v1", "passed": False,
              "failure_code": failure_code(error), **FALSE_FLAGS}
    if isinstance(error, signing.PreparationError) and hasattr(error, "public_inventory_diagnostic"):
        result["inventory_diagnostic"] = error.public_inventory_diagnostic
    if diagnostics is not None:
        # These fields contain fixed stages, measured public metadata and
        # bounded differences. Command output and exception text stay private.
        readback = diagnostics.get("readback", {})
        result["readback_diagnostic"] = {key: readback[key] for key in (
            "check", "content_types_metadata", "content_types_difference") if key in readback}
        result["pack_command"] = diagnostics.get("commands", {}).get("pack", {})
        for key in ("retention_measurement", "package_measurement"):
            if key in diagnostics:
                result[key] = diagnostics[key]
    return result


def make_failure_transport(output: Path, result: dict, diagnostics: dict) -> dict:
    """Retain one tiny receipt/XML ZIP within the existing failure allocation."""
    members = {"failure.json": (json.dumps(result) + "\n").encode()}
    descriptor = diagnostics.get("readback", {}).get("content_types_metadata")
    if descriptor is not None:
        path = output / "package-metadata/[Content_Types].xml"
        signing._ordinary(path)
        if (path.stat().st_size > 65536 or path.stat().st_size != descriptor["bytes"]
                or signing._sha256(path) != descriptor["sha256"]):
            raise ProductError("UNSIGNED_PRODUCT_PUBLIC_METADATA_CHANGED__UPLOAD_REFUSED")
        members["[Content_Types].xml"] = path.read_bytes()
    destination = output / "failure.zip"
    with destination.open("xb") as stream, zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
    if destination.stat().st_size > LIMITS["failure_receipt_bytes"]:
        raise ProductError("UNSIGNED_PRODUCT_PUBLIC_FAILURE_CAP_EXCEEDED__UPLOAD_REFUSED")
    package_content_digest(destination)
    with zipfile.ZipFile(destination) as archive:
        if set(archive.namelist()) != set(members) or any(archive.read(name) != raw for name, raw in members.items()):
            raise ProductError("UNSIGNED_PRODUCT_PUBLIC_FAILURE_READBACK_DIFFERS__UPLOAD_REFUSED")
    return {"bytes": destination.stat().st_size, "sha256": signing._sha256(destination),
            "members": sorted(members), "all_members_reopened": True}


def packet() -> dict:
    """Measure public preparation pins from a clean committed checkout."""
    commit = cloud_dev.git_preflight(ROOT, "rev-parse", "HEAD", phase="product.commit").strip()
    tree = cloud_dev.git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="product.tree").strip()
    cloud_dev.check_source(commit, tree)
    cloud_dev.check_python()
    cloud_dev.check_locks()
    from costflow import __version__
    if __version__ != VERSION:
        raise ProductError("UNSIGNED_PRODUCT_NONPRODUCTION_CANDIDATE_VERSION_DIFFERS")
    return {"schema": "costflow.unsigned_product_approval.v1", "enabled": False,
            "repository": signing.REPOSITORY, "owner": "justintanghx", "ref": REF,
            "source": {"commit": commit, "tree": tree}, "version": VERSION,
            "files": {name: signing._sha256(ROOT / name) for name in sorted(FILES)},
            "limits": LIMITS, "zero_spend_approved": False, "billing_evidence_sha256": ""}


def verify_packet(value: dict, context: dict) -> None:
    expected = packet()
    expected.update(enabled=True, zero_spend_approved=True,
                    billing_evidence_sha256=value.get("billing_evidence_sha256"))
    if not signing._same(value, expected) or not signing._hex(value["billing_evidence_sha256"]):
        raise ProductError("UNSIGNED_PRODUCT_EXACT_SEPARATELY_APPROVED_PRODUCT_ALLOCATION_REQUIRED")
    fixed = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": signing.REPOSITORY,
             "GITHUB_EVENT_NAME": "push", "GITHUB_REF": REF, "GITHUB_ACTOR": "justintanghx",
             "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_RUN_ATTEMPT": "1",
             "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted"}
    if any(context.get(key) != item for key, item in fixed.items()):
        raise ProductError("UNSIGNED_PRODUCT_SINGLE_OWNER_CREATED_HOSTED_WINDOWS_ATTEMPT_REQUIRED")
    if sys.platform != "win32" or not signing._hex(context.get("GITHUB_SHA"), 40):
        raise ProductError("UNSIGNED_PRODUCT_NATIVE_IMMUTABLE_WORKFLOW_REQUIRED")
    event = signing._json(Path(context["GITHUB_EVENT_PATH"]),
                          signing._sha256(Path(context["GITHUB_EVENT_PATH"])))
    if (event.get("created") is not True or event.get("deleted") is not False
            or event.get("forced") is not False or event.get("before") != "0" * 40
            or event.get("after") != context["GITHUB_SHA"]
            or event.get("ref") != REF):
        raise ProductError("UNSIGNED_PRODUCT_FRESH_ACTIVATION_REF_ONLY__RECREATION_AND_RETRIES_FORBIDDEN")
    verify_run_once(context)


def verify_run_once(context: dict) -> None:
    """Reject consumed/recreated refs via bounded same-repository API readback."""
    token = context.get("GITHUB_TOKEN")
    if not isinstance(token, str) or not token or len(token) > 4096 or not token.isascii():
        raise ProductError("UNSIGNED_PRODUCT_EPHEMERAL_READ_TOKEN_REQUIRED")
    try:
        runs = acquisition._json_response(acquisition.HttpTransport(),
            "https://api.github.com/repos/justintanghx/CostFlow/actions/runs?"
            "branch=cloud%2Funsigned-product-activation-v5&per_page=2",
            {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
             "X-GitHub-Api-Version": "2022-11-28"}, time.monotonic() + 30,
            stage="unsigned-run-history", retries=[])
    except Exception:
        raise ProductError("UNSIGNED_PRODUCT_RUN_HISTORY_UNAVAILABLE") from None
    items = runs.get("workflow_runs")
    if runs.get("total_count") != 1 or not isinstance(items, list) or len(items) != 1:
        raise ProductError("UNSIGNED_PRODUCT_RUN_ALLOCATION_ALREADY_CONSUMED")
    run = items[0]
    if (str(run.get("id")) != context.get("GITHUB_RUN_ID") or run.get("run_attempt") != 1
            or run.get("event") != "push" or run.get("head_sha") != context.get("GITHUB_SHA")
            or run.get("head_branch") != REF.removeprefix("refs/heads/")
            or run.get("path") != ".github/workflows/cloud-unsigned-product.yml"
            or run.get("actor", {}).get("login") != "justintanghx"
            or run.get("triggering_actor", {}).get("login") != "justintanghx"):
        raise ProductError("UNSIGNED_PRODUCT_RUN_HISTORY_IDENTITY_DIFFERS")


def make_transport(destination: Path, payload: Path, source: Path,
                   metadata: dict[str, bytes], rows: list[dict]) -> dict:
    """Write one measured ZIP and reopen every byte before upload eligibility."""
    if source.stat().st_size > LIMITS["source_archive_bytes"]:
        raise ProductError("UNSIGNED_PRODUCT_SOURCE_ARCHIVE_CAP_EXCEEDED")
    if sum(row["bytes"] for row in rows) > LIMITS["payload_bytes"]:
        raise ProductError("UNSIGNED_PRODUCT_UNSIGNED_PAYLOAD_CAP_EXCEEDED")
    if signing.inventory_rows(payload) != rows:
        raise ProductError("UNSIGNED_PRODUCT_PAYLOAD_CHANGED_BEFORE_TRANSPORT")
    expected = {"payload/" + row["path"]: row for row in rows}
    expected["source.zip"] = {"bytes": source.stat().st_size, "sha256": signing._sha256(source)}
    for name, raw in metadata.items():
        if name not in {"experiment.json", "policy.json", "evidence/identity.json",
                        "evidence/unsigned-build.json", "evidence/self-test.txt",
                        "package-metadata/[Content_Types].xml"}:
            raise ProductError("UNSIGNED_PRODUCT_TRANSPORT_METADATA_ALLOWLIST_DIFFERS")
        if len(raw) > signing.MAX_JSON:
            raise ProductError("UNSIGNED_PRODUCT_TRANSPORT_METADATA_CAP_EXCEEDED")
        expected[name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    with destination.open("xb") as output, zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.write(source, "source.zip")
        for row in rows:
            archive.write(payload / row["path"], "payload/" + row["path"])
            if output.tell() > LIMITS["transport_bytes"]:
                raise ProductError("UNSIGNED_PRODUCT_UNSIGNED_TRANSPORT_CAP_EXCEEDED__UPLOAD_REFUSED")
        for name, raw in metadata.items():
            archive.writestr(name, raw)
    if destination.stat().st_size > LIMITS["transport_bytes"]:
        raise ProductError("UNSIGNED_PRODUCT_UNSIGNED_TRANSPORT_CAP_EXCEEDED__UPLOAD_REFUSED")
    transport_bytes = destination.stat().st_size
    transport_sha256 = signing._sha256(destination)
    package_content_digest(destination)
    with zipfile.ZipFile(destination) as archive:
        if {info.filename for info in archive.infolist()} != set(expected):
            raise ProductError("UNSIGNED_PRODUCT_TRANSPORT_COVERAGE_DIFFERS")
        for info in archive.infolist():
            row = expected[info.filename]
            with archive.open(info) as member:
                actual = hashlib.file_digest(member, "sha256").hexdigest()
            if info.file_size != row["bytes"] or actual != row["sha256"]:
                raise ProductError("UNSIGNED_PRODUCT_TRANSPORT_MEMBER_DIFFERS")
    if signing.inventory_rows(payload) != rows or signing._sha256(source) != expected["source.zip"]["sha256"]:
        raise ProductError("UNSIGNED_PRODUCT_SOURCE_OR_PAYLOAD_CHANGED_DURING_TRANSPORT")
    if destination.stat().st_size != transport_bytes or signing._sha256(destination) != transport_sha256:
        raise ProductError("UNSIGNED_PRODUCT_TRANSPORT_CHANGED_DURING_READBACK")
    return {"bytes": transport_bytes, "sha256": transport_sha256,
            "files": len(expected), "all_members_reopened": True}


def require(condition, code):
    if not condition:
        raise ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_" + code)


def file_identity(path):
    signing._ordinary(path)
    return {"bytes": path.stat().st_size, "sha256": signing._sha256(path)}


def make_retained_transport(destination, source, setup, full, metadata, result, *, diagnostics=None):
    """Retain the real Setup and its exact embedded full package once, not payload duplicates."""
    require(set(metadata) == RETAINED_METADATA, "METADATA_COVERAGE")
    require(all(len(raw) <= signing.MAX_JSON for raw in metadata.values()), "METADATA_CAP")
    source_row, setup_row, full_row = map(file_identity, (source, setup, full))
    require(source_row["bytes"] <= LIMITS["source_archive_bytes"], "SOURCE_CAP")
    names = {row["path"]: row for row in result["packages"]}
    require({key: names[setup.name][key] for key in setup_row} == setup_row
            and {key: names[full.name][key] for key in full_row} == full_row, "PACKAGE_DRIFT")
    bundle = signing.verify_velopack_setup_bound(setup, full)
    content = package_content_digest(full)
    require(content == result["readback"]["full"]["content_digest"], "FULL_CONTENT_DRIFT")
    files = {"source.zip": source_row, "CostFlow-win-Setup.exe": setup_row}
    files.update({name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                  for name, raw in metadata.items()})
    manifest = {"schema": "costflow.retained_unsigned_package.v1", "source": result["source"],
        "version": VERSION, "retained_roles": ["setup"], "embedded_roles": ["full_nupkg"],
        "portable_bytes_retained": False, "files": files, "packages": result["packages"],
        "embedded_full": {**full_row, "content_digest": content},
        "bundle": {key: bundle[key] for key in ("embedded_offset", "embedded_bytes")},
        **FALSE_FLAGS}
    raw_manifest = (json.dumps(manifest, sort_keys=True) + "\n").encode()
    require(len(raw_manifest) <= signing.MAX_JSON, "MANIFEST_CAP")
    members = {**metadata, "artifact-manifest.json": raw_manifest}
    sizes = {**{name: row["bytes"] for name, row in files.items()},
             "artifact-manifest.json": len(raw_manifest)}
    # Stored ZIP, ASCII allowlisted names, no extras/comments/ZIP64. Fail before
    # creating an oversized upload; the selected layout's exact size is known.
    exact_bytes = 22 + sum(size + 76 + 2 * len(name.encode("ascii")) for name, size in sizes.items())
    if diagnostics is not None:
        diagnostics["retention_measurement"] = {"source_bytes": source_row["bytes"], "setup_bytes": setup_row["bytes"],
            "metadata_bytes": sum(len(raw) for raw in members.values()), "transport_bytes": exact_bytes,
            "transport_cap_bytes": LIMITS["transport_bytes"], "excess_bytes": max(0, exact_bytes - LIMITS["transport_bytes"])}
    require(exact_bytes <= LIMITS["transport_bytes"], "RETAINED_TRANSPORT_CAP__UPLOAD_REFUSED")
    with destination.open("xb") as stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as archive:
        archive.write(source, "source.zip")
        archive.write(setup, "CostFlow-win-Setup.exe")
        for name, raw in members.items():
            archive.writestr(name, raw)
    require(destination.stat().st_size == exact_bytes, "ZIP_SIZE_DIFFERS")
    package_content_digest(destination)
    with zipfile.ZipFile(destination) as archive:
        for name, row in files.items():
            with archive.open(name) as stream:
                require(archive.getinfo(name).file_size == row["bytes"]
                        and hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"], "TRANSPORT_MEMBER")
        require(archive.read("artifact-manifest.json") == raw_manifest, "MANIFEST_DRIFT")
    require(file_identity(source) == source_row and file_identity(setup) == setup_row
            and file_identity(full) == full_row, "INPUT_DRIFT")
    return {**file_identity(destination), "files": len(sizes), "all_members_reopened": True,
            "retained_roles": ["setup"], "embedded_roles": ["full_nupkg"]}


def read_retained_transport(transport, scratch, expected_source):
    """Independent data-only reader usable on Linux or Windows; never launch a PE."""
    before = file_identity(transport)
    require(0 < before["bytes"] <= LIMITS["transport_bytes"], "TRANSPORT_CAP")
    require(not scratch.exists() and not scratch.is_symlink(), "READBACK_REPLAY")
    scratch.mkdir(mode=0o700)
    with zipfile.ZipFile(transport) as archive:
        allowed = RETAINED_METADATA | {"source.zip", "CostFlow-win-Setup.exe", "artifact-manifest.json"}
        require(set(archive.namelist()) == allowed and len(archive.infolist()) == len(allowed), "RETAINED_COVERAGE")
        require(archive.getinfo("source.zip").file_size <= LIMITS["source_archive_bytes"]
                and archive.getinfo("CostFlow-win-Setup.exe").file_size <= LIMITS["transport_bytes"]
                and all(archive.getinfo(name).file_size <= signing.MAX_JSON
                        for name in RETAINED_METADATA | {"artifact-manifest.json"}), "RETAINED_UNPACKED_CAP")
        package_content_digest(transport)  # Path collisions, CRC, every bounded member.
        require(archive.getinfo("artifact-manifest.json").file_size <= signing.MAX_JSON, "MANIFEST_CAP")
        manifest = json.loads(archive.read("artifact-manifest.json"))
        require(manifest.get("schema") == "costflow.retained_unsigned_package.v1"
                and manifest.get("source") == expected_source and manifest.get("version") == VERSION, "MANIFEST_SOURCE")
        require(all(manifest.get(key) is False for key in FALSE_FLAGS), "QUALIFICATION_FLAGS")
        require(manifest.get("retained_roles") == ["setup"] and manifest.get("embedded_roles") == ["full_nupkg"]
                and manifest.get("portable_bytes_retained") is False, "RETAINED_ROLES")
        require(set(manifest["files"]) == allowed - {"artifact-manifest.json"}, "MANIFEST_COVERAGE")
        for name, row in manifest["files"].items():
            with archive.open(name) as stream:
                require(archive.getinfo(name).file_size == row["bytes"]
                        and hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"], "RETAINED_MEMBER")
        require(manifest["files"]["source.zip"]["bytes"] <= LIMITS["source_archive_bytes"], "SOURCE_CAP")
        for name in RETAINED_METADATA:
            require(archive.getinfo(name).file_size <= signing.MAX_JSON, "METADATA_CAP")
        experiment = json.loads(archive.read("experiment.json"))
        require(experiment["source"] == expected_source and experiment["version"] == VERSION
                and experiment["product_code_used"] is True and experiment["self_test_executed"] is True
                and experiment["pack_calls"] == 1 and experiment["patch_calls"] == 0
                and all(experiment.get(key) is False for key in FALSE_FLAGS), "PRODUCT_SCOPE")
        require(experiment["packages"] == manifest["packages"], "PACKAGE_MANIFEST")
        packages = {row["path"]: row for row in manifest["packages"]}
        require(len(packages) == len(manifest["packages"]) and sum(row["bytes"] for row in packages.values()) <= LIMITS["package_total_bytes"],
                "PACKAGE_INVENTORY_CAP")
        require(any({k: row[k] for k in ("bytes", "sha256")} == manifest["files"]["CostFlow-win-Setup.exe"] for row in packages.values())
                and any({k: row[k] for k in ("bytes", "sha256")} == {k: manifest["embedded_full"][k] for k in ("bytes", "sha256")}
                        for row in packages.values()), "RETAINED_PACKAGE_INVENTORY")
        policy = json.loads(archive.read("policy.json"))
        for name in ("source.zip", "CostFlow-win-Setup.exe"):
            with archive.open(name) as incoming, (scratch / name).open("xb") as outgoing:
                shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
    signing.verify_source_archive(policy, scratch / "source.zip")
    require(policy["source"]["commit"] == expected_source["commit"]
            and policy["source"]["tree"] == expected_source["tree"], "ARCHIVED_SOURCE")
    setup = scratch / "CostFlow-win-Setup.exe"
    full = scratch / ("CostFlow-" + VERSION + "-full.nupkg")
    with setup.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        marker = signing.VELOPACK_BUNDLE_MARKER
        position = data.find(marker)
        require(position >= 16 and data.find(marker, position + 1) == -1 and data[:2] == b"MZ", "BUNDLE_HEADER")
        offset, length = struct.unpack_from("<qq", data, position - 16)
        require(offset >= position + len(marker) and 0 < length <= LIMITS["package_total_bytes"]
                and offset + length <= len(data) and length == manifest["embedded_full"]["bytes"], "BUNDLE_BOUNDS")
        with full.open("xb") as outgoing:
            for start in range(offset, offset + length, 1024 * 1024):
                outgoing.write(data[start:min(start + 1024 * 1024, offset + length)])
    require(file_identity(full) == {k: manifest["embedded_full"][k] for k in ("bytes", "sha256")}, "EMBEDDED_FULL_HASH")
    content = package_content_digest(full)
    require(content == manifest["embedded_full"]["content_digest"], "EMBEDDED_FULL_CONTENT")
    bundle = signing.verify_velopack_setup_bound(setup, full)
    require({k: bundle[k] for k in manifest["bundle"]} == manifest["bundle"], "BUNDLE_MANIFEST")
    require(file_identity(transport) == before, "READBACK_TRANSPORT_DRIFT")
    return {"schema": "costflow.retained_unsigned_readback.v1", "passed": True, "source": expected_source,
            "transport": before, "embedded_full": file_identity(full), "full_content": content,
            "all_transport_members_reopened": True, "all_full_members_reopened": True, **FALSE_FLAGS}


def package_product(value: dict, build: Path, output: Path, diagnostics: dict | None = None) -> dict:
    """Reuse the actual cloud_dev builder and qualified locked-vpk readbacks."""
    verify_packet(value, os.environ)
    result = _package_unsigned(value, build, output, diagnostics)
    verify_packet(value, os.environ)
    signing._bound_public_file({"path": str(output / "public/unsigned-product.zip"), **result["transport"]})
    return result


def _package_unsigned(value: dict, build: Path, output: Path, diagnostics: dict | None = None,
                      *, retain_setup: bool = False, deadline: float | None = None) -> dict:
    """Same actual producer/readbacks; each public caller authenticates its scope."""
    build = Path(build).resolve()
    cloud_dev.unsigned_evidence(build, str(output / "build-evidence"),
                               **{"commit": value["source"]["commit"], "tree": value["source"]["tree"],
                                  "attempt": "1", "build_status": "success"})
    payload = build / "dist/CostFlow"
    rows = signing.inventory_rows(payload)
    if sum(row["bytes"] for row in rows) > LIMITS["payload_bytes"]:
        raise ProductError("UNSIGNED_PRODUCT_UNSIGNED_PAYLOAD_CAP_EXCEEDED")
    if (payload / "_internal/_baked_version.txt").read_text().strip() != VERSION:
        raise ProductError("UNSIGNED_PRODUCT_ACTUAL_BAKED_CANDIDATE_VERSION_DIFFERS")
    lock = json.loads((ROOT / mechanics.LOCK_NAME).read_text())
    mechanics.validate_lock(lock)
    archive = output / "vpk.nupkg"
    if deadline is None:
        mechanics.download_tool(archive, lock)
    else:
        mechanics.download_tool(archive, lock, deadline=deadline)
    tool = mechanics.extract_locked_tool(archive, output / "tool", lock)
    dotnet = shutil.which("dotnet.exe")
    if dotnet is None:
        raise ProductError("UNSIGNED_PRODUCT_PREINSTALLED__NET_8_REQUIRED__NO_RUNTIME_INSTALLATION")
    logs = output / "logs"
    logs.mkdir()
    env = mechanics.child_environment(os.environ)
    host = mechanics.host_identity(Path(dotnet).resolve())
    command = diagnostic_tool_command if retain_setup else mechanics.command
    runtimes = command([dotnet, "--list-runtimes"], output, env, logs, "runtimes", diagnostics)
    if not any(line.startswith("Microsoft.NETCore.App 8.0.") for line in runtimes.splitlines()):
        raise ProductError("UNSIGNED_PRODUCT_PREINSTALLED__NET_8_REQUIRED__NO_RUNTIME_INSTALLATION")
    release = output / "packages"
    release.mkdir()
    if diagnostics is None:
        diagnostics = {}
    command([dotnet, str(tool), "pack", "--packId", "CostFlow",
        "--packVersion", VERSION, "--packDir", str(payload), "--mainExe", "CostFlow.exe",
        "--runtime", "win-x64", "--outputDir", str(release), "--packTitle", "CostFlow",
        "--packAuthors", "CostFlow Internal", "--skipVeloAppCheck", "--noDefaultExclude"],
        output, env, logs, "pack", diagnostics, timeout_seconds=LIMITS["pack_timeout_seconds"])
    packages = signing.inventory_rows(release)
    diagnostics["package_measurement"] = {"bytes": sum(row["bytes"] for row in packages),
                                          "cap_bytes": LIMITS["package_total_bytes"], "files": len(packages)}
    if sum(row["bytes"] for row in packages) > LIMITS["package_total_bytes"]:
        raise ProductError("UNSIGNED_PRODUCT_EPHEMERAL_PACKAGE_CAP_EXCEEDED")
    if signing.inventory_rows(payload) != rows:
        raise ProductError("UNSIGNED_PRODUCT_PACK_MUTATED_UNSIGNED_INPUTS")
    metadata_output = output / "package-metadata"
    metadata_output.mkdir()
    readback = mechanics.validate_fixture_assets(payload, release / f"CostFlow-{VERSION}-full.nupkg",
        release / "CostFlow-win-Portable.zip", release / "CostFlow-win-Setup.exe", VERSION,
        lock["members"]["vendor/update.exe"]["sha256"], diagnostics,
        package_id="CostFlow", main_exe="CostFlow.exe", metadata_output=metadata_output)
    feed_path = release / "releases.win.json"
    signing._ordinary(feed_path)
    if feed_path.stat().st_size > signing.MAX_JSON:
        raise ProductError("UNSIGNED_PRODUCT_CANDIDATE_FEED_CAP_EXCEEDED")
    feed_value = signing._json(feed_path, signing._sha256(feed_path))
    assets = feed_value.get("Assets")
    if not isinstance(assets, list) or len(assets) != 1:
        raise ProductError("UNSIGNED_PRODUCT_FRESH_CANDIDATE_FEED_MUST_CONTAIN_ONE_FULL_PACKAGE_ONLY")
    row = feed._validate_asset(assets[0], label="candidate", candidate_prerelease=True)
    full = release / f"CostFlow-{VERSION}-full.nupkg"
    if row["Version"] != VERSION or row["Type"] != "Full":
        raise ProductError("UNSIGNED_PRODUCT_CANDIDATE_FEED_IDENTITY_DIFFERS")
    feed._require_matching_row([row], version=VERSION, package_type="Full",
                               local=feed._local_identity(full), expected_name=full.name)
    source = output / "source.zip"
    subprocess.run(["git", "archive", "--format=zip", "--output", str(source),
                    value["source"]["commit"]], cwd=ROOT, check=True, timeout=60)
    policy = cloud_dev.prepare_signing_policy(value["source"]["commit"], value["source"]["tree"])
    signing.verify_source_archive(policy, source)
    result = {"schema": "costflow.unsigned_product_result.v1", "passed": True,
        "source": value["source"], "version": VERSION, "product_code_used": True,
        "self_test_executed": True, "pack_calls": 1, "patch_calls": 0,
        "build": {"repository": signing.REPOSITORY, "event": os.environ["GITHUB_EVENT_NAME"],
                  "workflow_commit": os.environ["GITHUB_SHA"], "actor": os.environ["GITHUB_ACTOR"],
                  "run_id": os.environ["GITHUB_RUN_ID"], "run_attempt": 1,
                  "python": sys.version.split()[0], "pyinstaller": importlib.metadata.version("pyinstaller"),
                  "image_os": os.environ.get("ImageOS"), "image_version": os.environ.get("ImageVersion")},
        "payload": rows, "packages": packages, "readback": readback,
        "dotnet_host": host, "vpk_archive_sha256": signing._sha256(archive),
        "readback_diagnostic": diagnostics["readback"],
        "feed_sha256": signing._sha256(feed_path),
        "limits": LIMITS, **FALSE_FLAGS}
    # This experiment lacks retained acceptance reports. It cannot be relabelled
    # as the stricter existing signing intake by borrowing unrelated receipts.
    public = output / "public"
    public.mkdir()
    metadata = {"experiment.json": (json.dumps(result, indent=2) + "\n").encode(),
                "policy.json": (json.dumps(policy, indent=2) + "\n").encode(),
                "package-metadata/[Content_Types].xml": (metadata_output / "[Content_Types].xml").read_bytes()}
    metadata.update({"evidence/" + name: (build / name).read_bytes()
                     for name in ("identity.json", "unsigned-build.json", "self-test.txt")})
    if retain_setup:
        result["transport"] = make_retained_transport(public / "unsigned-package.zip", source,
            release / "CostFlow-win-Setup.exe", full, metadata, result, diagnostics=diagnostics)
    else:
        result["transport"] = make_transport(public / "unsigned-product.zip", payload, source, metadata, rows)
    if signing.inventory_rows(release) != packages or signing._sha256(archive) != lock["package"]["sha256"]:
        raise ProductError("UNSIGNED_PRODUCT_TOOL_OR_PACKAGES_CHANGED_DURING_FINAL_READBACK")
    return result


def diagnostic_authority(context, *, now=None):
    """An owner-dispatched, current-source build-only route; not production allocation."""
    fixed = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": signing.REPOSITORY,
             "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": DIAGNOSTIC_REF,
             "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
             "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
             "RUNNER_ENVIRONMENT": "github-hosted", "CF_CONFIRM_UNSIGNED_BUILD": "true",
             "CF_ZERO_INCREMENTAL_SPEND": "true"}
    require(sys.platform == "win32" and all(context.get(k) == v for k, v in fixed.items()), "HOST_AUTHORITY")
    require(signing._hex(context.get("CF_SOURCE_SHA"), 40) and signing._hex(context.get("CF_SOURCE_TREE"), 40)
            and context["CF_SOURCE_SHA"] == context.get("GITHUB_SHA") == context.get("CF_WORKFLOW_SHA"), "SOURCE_PIN")
    require(signing._hex(context.get("CF_ZERO_SPEND_SHA256")), "BUDGET_EVIDENCE")
    now = now or datetime.datetime.now(datetime.UTC)
    reviewed = datetime.datetime.fromisoformat(context["CF_BUDGET_REVIEWED_AT"].replace("Z", "+00:00"))
    require(reviewed.tzinfo is not None and reviewed.utcoffset().total_seconds() == 0
            and 0 <= (now - reviewed).total_seconds() <= DIAGNOSTIC_LIMITS["review_age_seconds"], "BUDGET_FRESHNESS")
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", context.get("CF_INCLUDED_UNITS", ""))
            and DIAGNOSTIC_LIMITS["reserved_standard_units"] <= Decimal(context["CF_INCLUDED_UNITS"]) <= 100000,
            "MINUTE_ALLOWANCE")
    require(re.fullmatch(r"[0-9]+", context.get("CF_INCLUDED_ARTIFACT_BYTES", ""))
            and LIMITS["upload_reserved_bytes"] <= int(context["CF_INCLUDED_ARTIFACT_BYTES"]) <= 2**60,
            "STORAGE_ALLOWANCE")
    cloud_dev.check_python()
    cloud_dev.check_source(context["CF_SOURCE_SHA"], context["CF_SOURCE_TREE"], "1",
                           env=diagnostic_environment(context))
    cloud_dev.check_locks()
    return {"commit": context["CF_SOURCE_SHA"], "tree": context["CF_SOURCE_TREE"]}


def diagnostic_deadline(context, key="CF_OPERATION_DEADLINE"):
    stamp = datetime.datetime.fromisoformat(context[key].replace("Z", "+00:00"))
    require(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0, "DEADLINE")
    remaining = (stamp - datetime.datetime.now(datetime.UTC)).total_seconds()
    require(0 < remaining <= DIAGNOSTIC_LIMITS["job_minutes"] * 60, "DEADLINE_EXPIRED")
    return time.monotonic() + remaining


def diagnostic_run_once(context):
    token = context.get("GITHUB_TOKEN")
    require(isinstance(token, str) and 0 < len(token) <= 4096 and token.isascii(), "READ_TOKEN")
    branch = urllib.parse.quote(DIAGNOSTIC_REF.removeprefix("refs/heads/"), safe="")
    try:
        runs = acquisition._json_response(acquisition.HttpTransport(),
            f"https://api.github.com/repos/{signing.REPOSITORY}/actions/workflows/375069873/runs?branch={branch}&per_page=2",
            {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"},
            time.monotonic() + 30, stage="unsigned-diagnostic-history", retries=[])
    except Exception:
        raise ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_HISTORY_UNAVAILABLE") from None
    require(runs.get("total_count") == 1 and len(runs.get("workflow_runs", [])) == 1, "RUN_ALLOCATION_CONSUMED")
    run = runs["workflow_runs"][0]
    require(str(run.get("id")) == context.get("GITHUB_RUN_ID") and run.get("run_attempt") == 1
            and run.get("event") == "workflow_dispatch" and run.get("head_sha") == context["GITHUB_SHA"]
            and run.get("head_branch") == DIAGNOSTIC_REF.removeprefix("refs/heads/")
            and run.get("path") == DIAGNOSTIC_WORKFLOW
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx",
            "RUN_IDENTITY")
    require(run.get("repository", {}).get("private") is True, "PRIVATE_ARTIFACT_REPOSITORY")


def diagnostic_environment(context, *, artifact_reader=False):
    env = mechanics.child_environment(context)
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", QT_QPA_PLATFORM="offscreen",
               PIP_NO_CACHE_DIR="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INPUT="1")
    for name in ("GITHUB_ACTIONS", "GITHUB_REPOSITORY", "GITHUB_EVENT_NAME", "GITHUB_REF",
                 "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR", "GITHUB_RUN_ATTEMPT", "GITHUB_RUN_ID",
                 "GITHUB_SHA", "RUNNER_OS", "RUNNER_ARCH", "RUNNER_ENVIRONMENT", "CF_WORKFLOW_SHA",
                 "CF_SOURCE_SHA", "CF_SOURCE_TREE", "CF_CONFIRM_UNSIGNED_BUILD", "CF_ZERO_INCREMENTAL_SPEND",
                 "CF_ZERO_SPEND_SHA256", "CF_BUDGET_REVIEWED_AT", "CF_INCLUDED_UNITS", "CF_INCLUDED_ARTIFACT_BYTES",
                 "CF_OPERATION_DEADLINE", "CF_CLEANUP_DEADLINE", "CF_ARTIFACT_DEADLINE"):
        if name in context:
            env[name] = context[name]
    if artifact_reader:
        # This read-only token is only for the authenticated artifact API, never
        # forwarded to setup/PyInstaller/self-test/vpk children or any redirect.
        env["GITHUB_TOKEN"] = context["GITHUB_TOKEN"]
    return env


def diagnostic_command(label, args, output, env, deadline, report, *, extra_logs=(), cwd=None):
    """Use the existing Job/process-group owner for this diagnostic's real children."""
    from scripts.cloud_wrapper_checkpoint import OwnedCommand

    log = output / (label + ".txt")
    row = {"stage": label, "started_monotonic": time.monotonic(), "exit_code": None,
           "timed_out": False, "cancel_requests": 0, "tree_cleanup_complete": False,
           "stream_bytes": 0, "captured_bytes": 0, "capture_error": False, "capture_overflow": False}
    report.setdefault("commands", []).append(row)
    handlers = {}
    def cancel(signum, frame):
        row["cancel_requests"] += 1
    owner = None
    reader = None
    stream = log.open("xb")
    def drain(pipe):
        try:
            while chunk := pipe.read1(8192):
                row["stream_bytes"] += len(chunk)
                kept = chunk[:max(0, DIAGNOSTIC_LIMITS["log_bytes"] - row["captured_bytes"])]
                stream.write(kept)
                row["captured_bytes"] += len(kept)
                row["capture_overflow"] = row["stream_bytes"] > DIAGNOSTIC_LIMITS["log_bytes"]
        except (OSError, ValueError):
            row["capture_error"] = True
        finally:
            pipe.close()
    try:
        for signum in (signal.SIGINT, signal.SIGTERM, *([signal.SIGBREAK] if hasattr(signal, "SIGBREAK") else [])):
            handlers[signum] = signal.signal(signum, cancel)
        require(time.monotonic() < deadline, "COMMAND_DEADLINE")
        owner = OwnedCommand(args, ROOT if cwd is None else cwd, env, subprocess.PIPE)
        reader = threading.Thread(target=drain, args=(owner.process.stdout,), daemon=True)
        reader.start()
        next_notice = 0.0
        while owner.process.poll() is None:
            now = time.monotonic()
            if now >= next_notice:
                print(json.dumps({"unsigned_build_stage": label, "remaining_seconds": round(max(0, deadline-now), 3)}), flush=True)
                _write_diagnostic_json(output / "progress.json", report)
                next_notice = now + 15
            require(not row["capture_overflow"] and not row["capture_error"]
                    and all(not p.exists() or (p.is_file() and not p.is_symlink()
                    and p.stat().st_size <= DIAGNOSTIC_LIMITS["log_bytes"]) for p in extra_logs), "LOG_CAP")
            require(not row["cancel_requests"], "COMMAND_CANCELLED")
            if now >= deadline:
                row["timed_out"] = True
                raise ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_COMMAND_TIMEOUT")
            time.sleep(0.05)
        row["exit_code"] = owner.process.returncode
    finally:
        try:
            if owner is not None:
                owner.close()
                row["tree_cleanup_complete"] = True
        finally:
            if reader is not None:
                reader.join(timeout=1)
                if reader.is_alive():
                    row["tree_cleanup_complete"] = False
                    row["capture_error"] = True
            stream.close()
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            row["finished_monotonic"] = time.monotonic()
            row["log_bytes"] = log.stat().st_size if log.exists() else 0
            _write_diagnostic_json(output / "progress.json", report)
    require(row["exit_code"] == 0 and row["tree_cleanup_complete"] and not row["cancel_requests"], "COMMAND_EXIT")
    require(row["log_bytes"] <= DIAGNOSTIC_LIMITS["log_bytes"] and not row["capture_overflow"]
            and not row["capture_error"], "LOG_CAP")


def diagnostic_tool_command(args, cwd, env, logs, label, diagnostics=None, *, timeout_seconds=120):
    """Only the diagnostic vpk/runtime calls; production mechanics stay unchanged."""
    require(label in {"runtimes", "pack"} and Path(cwd).is_dir(), "TOOL_STAGE")
    diagnostics = diagnostics if diagnostics is not None else {}
    owned = diagnostics.setdefault("tool_processes", {})
    try:
        diagnostic_command(label, args, logs, env,
            min(diagnostic_deadline(os.environ), time.monotonic()+timeout_seconds), owned, cwd=cwd)
    finally:
        row = owned.get("commands", [{}])[-1]
        diagnostics.setdefault("commands", {})[label] = {key: row.get(key) for key in (
            "exit_code", "timed_out", "log_bytes", "tree_cleanup_complete", "capture_overflow")}
    return (logs / (label + ".txt")).read_text(encoding="utf-8", errors="replace")


def _write_diagnostic_json(path, value):
    raw = (json.dumps(value, sort_keys=True) + "\n").encode()
    require(len(raw) <= DIAGNOSTIC_LIMITS["summary_bytes"], "SUMMARY_CAP")
    temporary = path.with_suffix(path.suffix + ".pending")
    with temporary.open("xb") as stream:
        stream.write(raw)
    os.replace(temporary, path)


def diagnostic_cleanup(work, deadline, report):
    """Literal inventory of the fresh private work root; preserve links/foreign state."""
    row = {"complete": False, "files": 0, "bytes": 0}
    report["cleanup"] = row
    require(work.is_dir() and not work.is_symlink() and not work.is_junction(), "CLEANUP_ROOT")
    files, directories = [], []
    for path in work.rglob("*"):
        require(time.monotonic() < deadline, "CLEANUP_TIMEOUT")
        require(not path.is_symlink() and not path.is_junction(), "CLEANUP_LINK")
        info = path.stat()
        if stat.S_ISDIR(info.st_mode):
            directories.append(path)
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "CLEANUP_FILE")
            files.append((path, info.st_size, info.st_mtime_ns))
            row["bytes"] += info.st_size
        require(len(files) + len(directories) <= 100000, "CLEANUP_COUNT")
    # No root/env redefinition, recursive deletion command, or arbitrary target.
    for path, size, modified in files:
        require(time.monotonic() < deadline, "CLEANUP_TIMEOUT")
        info = path.stat()
        require(not path.is_symlink() and not path.is_junction() and stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1 and (info.st_size, info.st_mtime_ns) == (size, modified), "CLEANUP_DRIFT")
        path.unlink()
        row["files"] += 1
    for path in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        require(time.monotonic() < deadline, "CLEANUP_TIMEOUT")
        path.rmdir()
    work.rmdir()
    row["complete"] = not work.exists()


def diagnostic_run(output):
    source = diagnostic_authority(os.environ)
    diagnostic_run_once(os.environ)  # Before dependency installation or any build.
    deadline = diagnostic_deadline(os.environ)
    cleanup_deadline = diagnostic_deadline(os.environ, "CF_CLEANUP_DEADLINE")
    require(0 < cleanup_deadline - deadline <= DIAGNOSTIC_LIMITS["cleanup_seconds"] + 1, "CLEANUP_RESERVATION")
    output = cloud_dev.fresh_output(str(output))
    work, public = output / "work", output / "public"
    work.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    report = {"schema": "costflow.unsigned_package_diagnostic.v1", "source": source,
              "run_id": os.environ["GITHUB_RUN_ID"], "attempt": 1, "passed": False,
              "scope": "actual_unsigned_build_pack_retention", "limits": DIAGNOSTIC_LIMITS,
              "cleanup": {"complete": False}, **FALSE_FLAGS}
    env = diagnostic_environment(os.environ)
    try:
        dotnet = shutil.which("dotnet.exe")
        require(dotnet is not None, "PREINSTALLED_NET8_REQUIRED")
        diagnostic_command("host-runtimes", [dotnet, "--list-runtimes"], output, env,
                           min(deadline, time.monotonic()+30), report)
        runtimes = (output / "host-runtimes.txt").read_text(encoding="utf-8", errors="replace")
        require(any(line.startswith("Microsoft.NETCore.App 8.0.") for line in runtimes.splitlines()), "PREINSTALLED_NET8_REQUIRED")
        venv, build, package = work / "venv", work / "build", work / "package"
        python = venv / "Scripts/python.exe"
        stages = (
            ("setup", [sys.executable, "-I", "-B", str(ROOT / "scripts/cloud_dev.py"), "setup", "--venv", str(venv)], "setup_seconds"),
            ("build", [str(python), "-I", "-B", str(ROOT / "scripts/cloud_dev.py"), "build-unsigned", "--output", str(build),
                       "--expected-commit", source["commit"], "--expected-tree", source["tree"], "--attempt", "1"], "build_self_test_seconds"),
            ("package", [str(python), "-I", "-B", str(Path(__file__)), "--diagnostic", "package", "--build", str(build), "--output", str(package)], "package_seconds"),
            ("local-readback", [str(python), "-I", "-B", str(Path(__file__)), "--diagnostic", "local-readback", "--output", str(package)], "local_readback_seconds"),
        )
        for label, args, cap in stages:
            diagnostic_command(label, args, output, env, min(deadline, time.monotonic() + DIAGNOSTIC_LIMITS[cap]), report,
                               extra_logs=(package / "logs/pack.txt", package / "logs/runtimes.txt"))
        transport = package / "public/unsigned-package.zip"
        report["transport"] = file_identity(transport)
        report["local_readback"] = signing._json(package / "local-readback.json", signing._sha256(package / "local-readback.json"))
        require(report["local_readback"]["passed"] is True, "LOCAL_READBACK")
        shutil.copyfile(transport, public / "unsigned-package.zip")
        require(file_identity(public / "unsigned-package.zip") == report["transport"], "PUBLICATION_DRIFT")
        report["checks_passed"] = True
    except BaseException as error:
        report["failure_code"] = failure_code(error)
        detail = work / "package/package-failure.json"
        if detail.is_file():
            try:
                require(detail.stat().st_size <= DIAGNOSTIC_LIMITS["summary_bytes"], "FAILURE_DETAIL_CAP")
                report["package_failure"] = signing._json(detail, signing._sha256(detail))
            except Exception:
                report["package_failure_unreadable"] = True
    finally:
        try:
            require(all(c["tree_cleanup_complete"] for c in report.get("commands", [])), "PROCESS_CLEANUP")
            diagnostic_cleanup(work, cleanup_deadline, report)
            diagnostic_authority(os.environ)
        except BaseException as error:
            report["cleanup_failure_code"] = failure_code(error)
        report["passed"] = report.get("checks_passed") is True and report["cleanup"]["complete"] is True and "cleanup_failure_code" not in report
        _write_diagnostic_json(public / "summary.json", report)
        if not report["passed"]:
            retained = public / "unsigned-package.zip"
            if retained.exists():
                require(file_identity(retained) == report["transport"], "FAILED_PUBLICATION_DRIFT")
                retained.unlink()
            make_failure_transport(output, report, {})
    print(json.dumps({"passed": report["passed"], "cleanup_complete": report["cleanup"]["complete"], **FALSE_FLAGS}))
    return 0 if report["passed"] else 1


class _ArtifactNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def download_diagnostic_artifact(destination, artifact_id, expected_sha, context, deadline):
    """Official artifact API only; credentials never follow its storage redirect."""
    require(type(artifact_id) is int and artifact_id > 0 and signing._hex(expected_sha), "ARTIFACT_ID")
    token = context.get("GITHUB_TOKEN")
    require(isinstance(token, str) and 0 < len(token) <= 4096 and token.isascii(), "READ_TOKEN")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    url = f"https://api.github.com/repos/{signing.REPOSITORY}/actions/artifacts/{artifact_id}"
    try:
        metadata = acquisition._json_response(acquisition.HttpTransport(), url, headers,
            min(deadline, time.monotonic() + 30), stage="unsigned-artifact-metadata", retries=[])
        require(metadata.get("id") == artifact_id and metadata.get("expired") is False
                and metadata.get("name") == "costflow-unsigned-package-" + context["GITHUB_RUN_ID"] + "-attempt1"
                and metadata.get("digest") == "sha256:" + expected_sha
                and type(metadata.get("size_in_bytes")) is int
                and 0 < metadata["size_in_bytes"] <= LIMITS["upload_reserved_bytes"] - ARTIFACT_RECEIPT_RESERVE,
                "ARTIFACT_METADATA")
        run = metadata.get("workflow_run", {})
        require(str(run.get("id")) == context["GITHUB_RUN_ID"] and run.get("head_sha") == context["GITHUB_SHA"]
                and run.get("head_branch") == DIAGNOSTIC_REF.removeprefix("refs/heads/"), "ARTIFACT_SOURCE")
        opener = urllib.request.build_opener(_ArtifactNoRedirect())
        try:
            response = opener.open(urllib.request.Request(url + "/zip", headers=headers), timeout=min(30, max(0.01, deadline-time.monotonic())))
        except urllib.error.HTTPError as redirect:
            if redirect.code != 302:
                problem = ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_ARTIFACT_REDIRECT_STATUS")
                problem.http_status = redirect.code
                redirect.close()
                raise problem from None
            location = redirect.headers.get("Location", "")
            redirect.close()
        else:
            response.close()
            raise ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_ARTIFACT_REDIRECT_REQUIRED")
        parsed = urllib.parse.urlsplit(location)
        require(parsed.scheme == "https" and parsed.username is None and parsed.password is None
                and parsed.port in (None, 443) and parsed.hostname is not None
                and (parsed.hostname.endswith(".blob.core.windows.net")
                     or parsed.hostname.endswith(".actions.githubusercontent.com")), "ARTIFACT_STORAGE_ORIGIN")
        # No Authorization, no automatic second redirect, no signed URL in reports.
        request = urllib.request.Request(location, headers={"Accept": "application/zip"})
        with opener.open(request, timeout=min(30, max(0.01, deadline-time.monotonic()))) as incoming, destination.open("xb") as outgoing:
            require(incoming.status == 200, "ARTIFACT_DOWNLOAD_STATUS")
            count = 0
            while chunk := incoming.read(1024 * 1024):
                require(time.monotonic() < deadline, "ARTIFACT_DOWNLOAD_TIMEOUT")
                count += len(chunk)
                require(count <= metadata["size_in_bytes"] <= LIMITS["upload_reserved_bytes"], "ARTIFACT_DOWNLOAD_CAP")
                outgoing.write(chunk)
        actual = file_identity(destination)
        require(actual == {"bytes": metadata["size_in_bytes"], "sha256": expected_sha}, "ARTIFACT_DOWNLOAD_HASH")
        return actual
    except ProductError:
        raise
    except Exception:
        raise ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_ARTIFACT_DOWNLOAD_FAILED") from None


def read_diagnostic_artifact(archive_path, scratch, expected_source, expected_run, expected_sha):
    """Read the actual GitHub outer ZIP and retained inner package, in a new process."""
    before = file_identity(archive_path)
    require(before["sha256"] == expected_sha and before["bytes"] <= LIMITS["upload_reserved_bytes"], "OUTER_HASH")
    require(not scratch.exists() and not scratch.is_symlink(), "OUTER_READBACK_REPLAY")
    scratch.mkdir(mode=0o700)
    with zipfile.ZipFile(archive_path) as archive:
        require(archive.namelist() and set(archive.namelist()) == {"unsigned-package.zip", "summary.json"}
                and len(archive.infolist()) == 2, "OUTER_COVERAGE")
        require(archive.getinfo("summary.json").file_size <= DIAGNOSTIC_LIMITS["summary_bytes"], "OUTER_SUMMARY_CAP")
        require(archive.getinfo("unsigned-package.zip").file_size <= LIMITS["transport_bytes"], "OUTER_TRANSPORT_CAP")
        package_content_digest(archive_path)
        summary = json.loads(archive.read("summary.json"))
        require(summary["source"] == expected_source and summary["run_id"] == expected_run
                and summary["attempt"] == 1 and summary["passed"] is True and summary["checks_passed"] is True
                and summary["cleanup"]["complete"] is True
                and all(summary.get(key) is False for key in FALSE_FLAGS), "OUTER_TERMINAL")
        transport = scratch / "unsigned-package.zip"
        require(archive.getinfo("unsigned-package.zip").file_size <= LIMITS["transport_bytes"], "OUTER_TRANSPORT_CAP")
        with archive.open("unsigned-package.zip") as incoming, transport.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
    require(file_identity(transport) == summary["transport"], "OUTER_TRANSPORT_HASH")
    result = read_retained_transport(transport, scratch / "inner", expected_source)
    require(file_identity(archive_path) == before, "OUTER_DRIFT")
    return {"schema": "costflow.actual_artifact_readback.v1", "passed": True,
            "source": expected_source, "run_id": expected_run, "artifact": before,
            "outer_zip_crc_and_all_members_read": True, "inner": result, **FALSE_FLAGS}


FULL_INPUT_SOURCE = {"commit": "71a3d52c83fd0a7b42e6476c72949b80859b972e",
                     "tree": "26914ff1c82be4893ae3a3f84feacd29c1faea7e"}
FULL_INPUT_PINS = {
    "scripts/build_full_setup.py": {"bytes": 11598, "sha256": "16b8fd7f2f8198b2bf34aa86ead43ef659fe8f4118257272918385739148fe35"},
    "installer/CostFlow-Full-Setup.iss": {"bytes": 10206, "sha256": "4313c1a5680fe6c28a736734321c0efab175f3bf92131cc9f1cbae54cdef8d6d"},
    "velopack_poc/InstallCert.ps1": {"bytes": 2664, "sha256": "162af7974c774d68a3ba84f9e97ddd9a06bdbcadd5c643d075d6a942a5070ae9"},
    "scripts/cloud_inno_compiler_lock.json": {"bytes": 16988, "sha256": "c44e4bc9d2993bba84b68fede783b7f6e0a772df9a1811445b6af0f776e9776e"},
    "scripts/cloud_inno_extract_windows_lock.json": {"bytes": 4179, "sha256": "5e5ce0cad603feade8b7a3d2eecd0a1fad0c39c24c6be99d66395932cd04f7b5"}}
FULL_PUBLIC_CA = {"bytes": 1382, "sha256": "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9"}
FULL_PREPARATION_FLAGS = {**FALSE_FLAGS, "ready": False, "enabled": False,
    "execution_authorized": False, "execution_enabled": False,
    "compiler_executed": False, "extractor_executed": False,
    "authenticated_api_provenance_verified": False, "signer_intake_accepted": False}
FULL_CONSTRUCTION_ENABLED = True  # Reviewed unsigned diagnostic only; no signing authority.


def prepare_retained_full_setup(outer, output, expected_source, expected_run, expected_sha, public_ca):
    """Stage the real retained unsigned Setup and fixed public outer inputs as data.

    A manifest is a construction preview, never production lock admission or a
    signed-inner completion. No compiler, extractor, installer, key or network
    operation is available here. The original artifact is independently read
    with the existing complete retained-package reader before staging.
    """
    require(set(expected_source) == {"commit", "tree"}
            and all(signing._hex(value, 40) for value in expected_source.values())
            and isinstance(expected_run, str) and re.fullmatch(r"[1-9][0-9]*", expected_run)
            and signing._hex(expected_sha), "FULL_PREPARED_ORIGIN")
    outer, public_ca = Path(outer), Path(public_ca)
    signing._ordinary(outer)
    signing._ordinary(public_ca)
    require(public_ca.suffix.lower() == ".cer" and file_identity(public_ca) == FULL_PUBLIC_CA,
            "FULL_PUBLIC_CA")
    require(Path(full_builder.__file__).absolute() == ROOT / "scripts/build_full_setup.py",
            "FULL_BUILDER_ROOT")

    def unchanged_inputs():
        for name, pin in FULL_INPUT_PINS.items():
            signing._ordinary(ROOT / name)
            require(file_identity(ROOT / name) == pin, "FULL_CONTROLLER_INPUT")
        signing._ordinary(public_ca)
        require(file_identity(public_ca) == FULL_PUBLIC_CA, "FULL_PUBLIC_CA")

    unchanged_inputs()
    before = file_identity(outer)
    target = Path(output).absolute()
    require(".." not in target.parts and not any(p.is_symlink() or p.is_junction()
            for p in (target, *target.parents)), "FULL_OUTPUT_ALIAS")
    output = cloud_dev.fresh_output(str(target))
    report = {"schema": "costflow.retained_full_setup_preparation.v1", "passed": False,
              "producer_source": expected_source, "producer_run_id": expected_run,
              "original_artifact": before, **FULL_PREPARATION_FLAGS}
    try:
        report["readback"] = read_diagnostic_artifact(outer, output / "readback",
            expected_source, expected_run, expected_sha)
        setup = output / "readback/inner/CostFlow-win-Setup.exe"
        signing._ordinary(setup)
        setup_pin = file_identity(setup)
        staging = output / "staged"
        staging.mkdir(mode=0o700)
        full_builder.stage_public_inputs(staging, ROOT / "installer/CostFlow-Full-Setup.iss",
            setup, public_ca, ROOT / "velopack_poc/InstallCert.ps1")
        copies = {
            "installer/CostFlow-Full-Setup.iss": FULL_INPUT_PINS["installer/CostFlow-Full-Setup.iss"],
            "dist_full/CostFlow-Setup.exe": setup_pin, "dist_full/costflow_ca.cer": FULL_PUBLIC_CA,
            "dist_full/InstallCert.ps1": FULL_INPUT_PINS["velopack_poc/InstallCert.ps1"]}
        rows = [{"path": name, **pin} for name, pin in sorted(copies.items())]
        signing._inventory(rows, staging)
        preview = {"schema": "costflow.full_setup_unsigned_inputs.v1", "version": VERSION,
            "producer_source": expected_source, "producer_run_id": expected_run,
            "original_artifact": before, "controller_input_source": FULL_INPUT_SOURCE,
            "controller_inputs": FULL_INPUT_PINS, "inner_setup_kind": "unsigned_retained_product",
            "files": rows, "expected_output_name": "CostFlow-Full-Setup-" + VERSION + ".exe",
            "compiled_installer": None,
            "extracted_files": [{"path": "tmp/" + Path(name).name, **pin}
                                for name, pin in sorted(copies.items()) if name.startswith("dist_full/")],
            **FULL_PREPARATION_FLAGS}
        preview_path = output / "full-setup-inputs.preview.json"
        _write_diagnostic_json(preview_path, preview)
        preview_pin = file_identity(preview_path)
        expected_preview = (json.dumps(preview, sort_keys=True) + "\n").encode()
        require(preview_pin == {"bytes": len(expected_preview),
                               "sha256": hashlib.sha256(expected_preview).hexdigest()}, "FULL_PREVIEW_DRIFT")
        unchanged_inputs()
        signing._inventory(rows, staging)
        require(file_identity(setup) == setup_pin and file_identity(outer) == before,
                "FULL_ORIGINAL_DRIFT")
        require(file_identity(preview_path) == preview_pin, "FULL_PREVIEW_DRIFT")
        report.update(passed=True, prepared_inputs=preview_pin, staged_files=4,
            required_next_gate="original artifact API provenance and exact unsigned construction intake; native compile/readback and owned Job cleanup; separate signed-inner and outer-signature admission")
        return report
    except BaseException as error:
        report["failure_code"] = failure_code(error)
        raise
    finally:
        _write_diagnostic_json(output / "preparation.json", report)


def construct_retained_full_setup(outer, output, expected_source, expected_run, expected_sha,
                                  public_ca, compiler_root, extractor, *, deadline):
    """Closed unsigned construction adapter, separate from signed-inner admission.

    Re-read the retained original through the existing data preparation, compile
    once with the unchanged ISS, and read back the exact three public files and
    nested full package. No signing owner, credential, installer or trust call.
    The literal closed entry is changed only by a future reviewed source change.
    """
    require(FULL_CONSTRUCTION_ENABLED is True, "FULL_CONSTRUCTION_DISABLED")
    require(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_OS") == "Windows"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "FULL_CONSTRUCTION_HOST")
    from scripts import cloud_full_setup as full
    from scripts import cloud_wrapper_checkpoint as wrapper
    from scripts import read_inno_payload as inno

    wrapper.process_identity_preflight()
    compiler_root, extractor = Path(compiler_root), Path(extractor)
    source_pins = {name: file_identity(ROOT / name) for name in
                  ("scripts/cloud_unsigned_product.py", "scripts/cloud_full_setup.py", "scripts/read_inno_payload.py")}

    def check_tools():
        wrapper.budget(deadline)
        for name, pin in {**FULL_INPUT_PINS, **source_pins}.items():
            require(file_identity(ROOT / name) == pin, "FULL_CONSTRUCTION_SOURCE_DRIFT")
        compiler = json.loads((ROOT / full.COMPILER_LOCK).read_bytes())
        lock = json.loads((ROOT / full.EXTRACTOR_LOCK).read_bytes())
        require(compiler.get("schema") == "costflow.inno_compiler_tool.v1"
                and compiler.get("platform") == "windows-x86_64" and compiler.get("version") == "6.4.0"
                and compiler.get("signing_allowed") is False
                and compiler.get("installer_execution_allowed") is False, "FULL_CONSTRUCTION_COMPILER")
        require(lock.get("schema") == "costflow.inno_extract_tool.v1"
                and lock.get("platform") == "windows-x86_64"
                and lock.get("unknown_versions_refused") is True
                and lock.get("installer_execution_allowed") is False
                and lock.get("qualified_setup_data_versions") == ["6.4.0.1 (unicode)"],
                "FULL_CONSTRUCTION_EXTRACTOR")
        for root in (compiler_root, extractor.parent):
            require(root.is_absolute() and ".." not in root.parts and root.is_dir()
                    and not any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)),
                    "FULL_CONSTRUCTION_TOOL_ROOT")
        expected = inno.known_inventory(compiler["members"])
        require({"ISCC.exe", "ISCmplr.dll", "ISPP.dll", "Default.isl"} <= set(expected)
                and inno.extracted_inventory(compiler_root) == expected, "FULL_CONSTRUCTION_COMPILER_DRIFT")
        require(file_identity(extractor) == lock["binary"]
                and inno.extracted_inventory(extractor.parent) == inno.known_inventory(lock["members"]),
                "FULL_CONSTRUCTION_EXTRACTOR_DRIFT")
        return compiler_root / "ISCC.exe", lock

    iscc, lock = check_tools()
    target = Path(output).absolute()
    require(".." not in target.parts and not any(p.is_symlink() or p.is_junction()
            for p in (target, *target.parents)), "FULL_OUTPUT_ALIAS")
    output = cloud_dev.fresh_output(str(target))
    report = {"schema": "costflow.retained_full_setup_construction.v1", "passed": False,
              "producer_source": expected_source, "producer_run_id": expected_run,
              "tool_execution": {role: {"attempted": False, "completed_calls": 0, "target_started": False}
                                 for role in ("compiler", "extractor")},
              "processes": [], "temporary_cleanup_complete": False, **FULL_PREPARATION_FLAGS}
    work = None
    primary_error = None
    filename = "CostFlow-Full-Setup-" + VERSION + ".exe"
    try:
        inputs = output / "inputs"
        preparation = prepare_retained_full_setup(outer, inputs, expected_source, expected_run, expected_sha, public_ca)
        preview_path = inputs / "full-setup-inputs.preview.json"
        preview = signing._json(preview_path, preparation["prepared_inputs"]["sha256"])
        preparation_pin = file_identity(inputs / "preparation.json")
        full_package = inputs / "readback/inner" / ("CostFlow-" + VERSION + "-full.nupkg")
        setup = inputs / "staged/dist_full/CostFlow-Setup.exe"
        full_pin = preparation["readback"]["inner"]["embedded_full"]

        def unchanged_inputs():
            check_tools()
            require(file_identity(Path(outer)) == preparation["original_artifact"]
                    and file_identity(preview_path) == preparation["prepared_inputs"]
                    and file_identity(inputs / "preparation.json") == preparation_pin
                    and file_identity(full_package) == full_pin, "FULL_CONSTRUCTION_INPUT_DRIFT")
            signing._inventory(preview["files"], inputs / "staged")

        unchanged_inputs()
        import tempfile

        work = Path(tempfile.mkdtemp(prefix="inno-owned-", dir=output))
        logs = output / "logs"
        logs.mkdir()
        staged = full_builder.stage_public_inputs(work, inputs / "staged/installer/CostFlow-Full-Setup.iss",
            setup, inputs / "staged/dist_full/costflow_ca.cer", inputs / "staged/dist_full/InstallCert.ps1")
        signing._inventory(preview["files"], work)
        compiled = work / "compiled"
        compiled.mkdir()

        def command(label, args):
            unchanged_inputs()
            role = "compiler" if label == "compile" else "extractor"
            # Popen owns a launcher, not direct evidence of the target child.
            # Preserve uncertainty even when later checks or reader calls fail.
            report[role + "_executed"] = None
            report["tool_execution"][role].update(attempted=True, target_started=None)
            row = {"stage": label, "attempted": True, "completed": False,
                   "target_started": None, "exit_code": None, "tree_cleanup_complete": False}
            report["processes"].append(row)
            try:
                text = full.command(args, work, logs / (label + ".log"), deadline, row)
            finally:
                row["completed"] = row.get("exit_code") is not None
                report["tool_execution"][role]["completed_calls"] += int(row["completed"])
            require(row.get("tree_cleanup_complete") is True, "FULL_CONSTRUCTION_TREE_CLEANUP")
            unchanged_inputs()
            return text

        command("compile", full_builder.compiler_arguments(iscc, VERSION, compiled, staged))
        require({p.name for p in compiled.iterdir()} == {filename}, "FULL_CONSTRUCTION_OUTPUT_SCOPE")
        unsigned = compiled / filename
        unsigned_pin = file_identity(unsigned)
        require(0 < unsigned_pin["bytes"] <= LIMITS["package_total_bytes"], "FULL_CONSTRUCTION_OUTPUT_CAP")
        native_rows = preview["files"] + [{"path": "compiled/" + filename, **unsigned_pin}]
        signing._inventory(native_rows, work)
        counter = 0

        def read(tool, args):
            nonlocal counter
            counter += 1
            return command("extract-" + str(counter), [str(tool), *args])

        extracted = work / "unsigned-readback"
        report["extraction"] = inno._extract_known_public_bytes(extractor, lock, unsigned,
            {"schema": "costflow.inno_known_input.v1", "installer": unsigned_pin,
             "files": preview["extracted_files"]}, extracted, run=read)
        report["nested"] = signing.verify_inno_payload_bound(extracted, setup,
            inputs / "staged/dist_full/costflow_ca.cer", inputs / "staged/dist_full/InstallCert.ps1", full_package)
        signing._inventory(native_rows + [{**row, "path": "unsigned-readback/" + row["path"]}
                                          for row in preview["extracted_files"]], work)
        unchanged_inputs()
        require(file_identity(unsigned) == unsigned_pin, "FULL_CONSTRUCTION_OUTPUT_DRIFT")
        (output / "unsigned").mkdir()
        final = output / "unsigned" / filename
        with final.open("xb") as outgoing, unsigned.open("rb") as incoming:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
        require(file_identity(final) == unsigned_pin, "FULL_CONSTRUCTION_COPY_DRIFT")
        unchanged_inputs()
        report.update(passed=True, compiled_installer=unsigned_pin, prepared_inputs=preparation["prepared_inputs"],
                      extracted_files=3, original_artifact=preparation["original_artifact"])
    except BaseException as error:
        primary_error = error
        report["failure_code"] = failure_code(error)
    finally:
        if work is not None:
            try:
                require(all(row.get("tree_cleanup_complete") is True for row in report["processes"]),
                        "FULL_CONSTRUCTION_TREE_CLEANUP")
                full.cleanup(work, filename, output, report["passed"], published_directory="unsigned")
                report["temporary_cleanup_complete"] = True
            except BaseException as error:
                report["passed"] = False
                report["cleanup_failure_code"] = failure_code(error)
                if primary_error is None:
                    primary_error = error
        _write_diagnostic_json(output / "construction.json", report)
    if primary_error is not None:
        raise primary_error
    return report


def prepare_retained_payload(outer, output, expected_source, expected_run, expected_sha):
    """Prepare existing signer inventory data from retained bytes; grant no intake.

    No build, pack, PE execution, signing, network or policy activation. The
    original producer/archive stays immutable; its authenticated API provenance
    and the signer's exact producer profile still require separate admission.
    """
    require(set(expected_source) == {"commit", "tree"}
            and all(signing._hex(value, 40) for value in expected_source.values())
            and isinstance(expected_run, str) and re.fullmatch(r"[1-9][0-9]*", expected_run)
            and signing._hex(expected_sha), "PREPARED_ORIGIN")
    outer = Path(outer)
    before = file_identity(outer)
    target = Path(output).absolute()
    require(".." not in target.parts and not any(p.is_symlink() or p.is_junction()
            for p in (target, *target.parents)), "PREPARED_OUTPUT_ALIAS")
    output = cloud_dev.fresh_output(str(target))
    report = {"schema": "costflow.retained_payload_preparation.v1", "passed": False,
              "producer_source": expected_source, "producer_run_id": expected_run,
              "original_artifact": before, "authenticated_api_provenance_verified": False,
              "signer_intake_accepted": False, "execution_enabled": False, **FALSE_FLAGS}
    try:
        report["readback"] = read_diagnostic_artifact(outer, output / "readback",
            expected_source, expected_run, expected_sha)
        transport = output / "readback/unsigned-package.zip"
        with zipfile.ZipFile(transport) as archive:
            experiment = json.loads(archive.read("experiment.json"))
            rows = experiment.get("payload")
            declared = signing._declared_inventory(rows)
            require("CostFlow.exe" in declared and "_internal/_baked_version.txt" in declared
                    and all(name == "CostFlow.exe" or name.startswith("_internal/") for name in declared)
                    and sum(row["bytes"] for row in rows) <= LIMITS["payload_bytes"], "PREPARED_PAYLOAD_SCOPE")
            metadata = []
            metadata_root = output / "metadata"
            metadata_root.mkdir(mode=0o700)
            for name in sorted(set(archive.namelist()) - {"CostFlow-win-Setup.exe"}):
                with archive.open(name) as stream:
                    metadata.append({"path": name, "bytes": archive.getinfo(name).file_size,
                                     "sha256": hashlib.file_digest(stream, "sha256").hexdigest()})
                destination = metadata_root.joinpath(*name.split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as incoming, destination.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
        full = output / "readback/inner" / ("CostFlow-" + VERSION + "-full.nupkg")
        payload = output / "payload"
        payload.mkdir(mode=0o700)
        generated = {"Squirrel.exe", "CostFlow_ExecutionStub.exe", "sq.version"}
        with zipfile.ZipFile(full) as archive:
            require({name.removeprefix("lib/app/") for name in archive.namelist()
                     if name.startswith("lib/app/")} == set(declared) | generated, "PREPARED_APP_COVERAGE")
            for name, row in declared.items():
                entry = archive.getinfo("lib/app/" + name)
                require(entry.file_size == row["bytes"], "PREPARED_MEMBER_SIZE")
                destination = payload.joinpath(*name.split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as incoming, destination.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
        signing._inventory(rows, payload)
        signing._inventory(metadata, metadata_root)
        require((payload / "_internal/_baked_version.txt").read_text().strip() == VERSION, "PREPARED_BAKED_VERSION")
        inventory = {"schema": "costflow.fixed_signing_inventory.v1", "source": expected_source,
                     "files": sorted(rows, key=lambda row: row["path"]),
                     "sign_targets": ["CostFlow.exe"], "transport_metadata": metadata}
        raw = json.dumps(inventory, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        require(len(raw) <= signing.MAX_JSON, "PREPARED_INVENTORY_CAP")
        (output / "normalized-inventory.preview.json").write_bytes(raw)
        preview = file_identity(output / "normalized-inventory.preview.json")
        require(preview == {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}, "PREPARED_PREVIEW_DRIFT")
        signing._inventory(rows, payload)
        signing._inventory(metadata, metadata_root)
        require(file_identity(outer) == before, "PREPARED_ORIGINAL_DRIFT")
        report.update(passed=True, prepared_inventory=preview,
            payload_files=len(rows), payload_bytes=sum(row["bytes"] for row in rows),
            normalized_sign_targets=["CostFlow.exe"], generated_wrapper_targets_excluded=sorted(generated),
            required_next_gate="explicit retained-transport producer/profile admission; fresh same-source CI; owner signing authority")
        return report
    except BaseException as error:
        report["failure_code"] = failure_code(error)
        raise
    finally:
        _write_diagnostic_json(output / "preparation.json", report)


def diagnostic_artifact_worker(output, artifact_id, expected_sha):
    source = diagnostic_authority(os.environ)
    deadline = diagnostic_deadline(os.environ, "CF_ARTIFACT_DEADLINE")
    work = output / "artifact-work"
    require(not work.exists() and not work.is_symlink(), "ARTIFACT_REPLAY")
    work.mkdir(mode=0o700)
    report = {"passed": False, "cleanup": {"complete": False}, **FALSE_FLAGS}
    try:
        archive = work / "downloaded-artifact.zip"
        download_diagnostic_artifact(archive, artifact_id, expected_sha, os.environ,
                                     deadline - DIAGNOSTIC_LIMITS["artifact_cleanup_seconds"])
        report.update(read_diagnostic_artifact(archive, work / "readback", source, os.environ["GITHUB_RUN_ID"], expected_sha))
    except BaseException as error:
        report["passed"] = False
        report["failure_code"] = failure_code(error)
        if type(getattr(error, "http_status", None)) is int:
            report["http_status"] = error.http_status
    finally:
        try:
            diagnostic_cleanup(work, deadline, report)
        except BaseException as error:
            report["passed"] = False
            report["cleanup_failure_code"] = failure_code(error)
        _write_diagnostic_json(output / "artifact-worker.json", report)
    require(report["passed"] and report["cleanup"]["complete"], "ACTUAL_ARTIFACT_READBACK")
    diagnostic_authority(os.environ)


def diagnostic_artifact(output, artifact_id, expected_sha):
    source = diagnostic_authority(os.environ)
    deadline = min(diagnostic_deadline(os.environ, "CF_ARTIFACT_DEADLINE"),
                   time.monotonic() + DIAGNOSTIC_LIMITS["artifact_readback_seconds"])
    env = diagnostic_environment(os.environ, artifact_reader=True)
    env["CF_ARTIFACT_DEADLINE"] = (datetime.datetime.now(datetime.UTC)
        + datetime.timedelta(seconds=deadline-time.monotonic())).isoformat()
    report = {"schema": "costflow.unsigned_artifact_terminal.v1", "passed": False,
              "source": source, "artifact_id": artifact_id, "artifact_sha256": expected_sha, **FALSE_FLAGS}
    try:
        diagnostic_command("artifact-readback", [sys.executable, "-I", "-B", str(Path(__file__)),
            "--diagnostic", "artifact-worker", "--output", str(output), "--artifact-id", str(artifact_id),
            "--artifact-sha256", expected_sha], output, env,
            deadline - DIAGNOSTIC_LIMITS["artifact_cleanup_seconds"], report)
        worker = signing._json(output / "artifact-worker.json", signing._sha256(output / "artifact-worker.json"))
        require(worker["passed"] and worker["cleanup"]["complete"], "ARTIFACT_TERMINAL")
        report["readback"] = worker
        report["passed"] = True
    except BaseException as error:
        report["failure_code"] = failure_code(error)
        worker_path = output / "artifact-worker.json"
        if worker_path.is_file():
            try:
                require(worker_path.stat().st_size <= DIAGNOSTIC_LIMITS["summary_bytes"], "WORKER_REPORT_CAP")
                report["readback"] = signing._json(worker_path, signing._sha256(worker_path))
            except Exception:
                report["worker_report_unreadable"] = True
        # A killed download/reader cannot self-clean; the outer owner has reaped
        # its children, so inventory and delete only this fresh private work.
        if (output / "artifact-work").exists():
            try:
                require(all(c["tree_cleanup_complete"] for c in report.get("commands", [])), "ARTIFACT_PROCESS_CLEANUP")
                diagnostic_cleanup(output / "artifact-work", deadline, report)
            except BaseException as cleanup_error:
                report["cleanup_failure_code"] = failure_code(cleanup_error)
    _write_diagnostic_json(output / "artifact-readback.json", report)
    print(json.dumps(report, sort_keys=True))  # Fixed predicates/hashes/counts only.
    return 0 if report["passed"] else 1


def select_diagnostic_upload(output):
    source = diagnostic_authority(os.environ)
    path = output / "public/summary.json"
    signing._ordinary(path)
    require(path.stat().st_size <= DIAGNOSTIC_LIMITS["summary_bytes"], "SUMMARY_CAP")
    summary = signing._json(path, signing._sha256(path))
    require(summary["source"] == source and summary["run_id"] == os.environ["GITHUB_RUN_ID"]
            and all(summary.get(key) is False for key in FALSE_FLAGS), "UPLOAD_SOURCE")
    if summary["passed"]:
        require(summary["cleanup"]["complete"] is True and summary["checks_passed"] is True, "UPLOAD_CLEANUP")
        require(file_identity(output / "public/unsigned-package.zip") == summary["transport"]
                and summary["transport"]["bytes"] <= LIMITS["transport_bytes"], "UPLOAD_TRANSPORT")
        require({p.name for p in (output / "public").iterdir()} == {"summary.json", "unsigned-package.zip"}, "UPLOAD_COVERAGE")
        return output / "public"
    failure = output / "failure.zip"
    require(file_identity(failure)["bytes"] <= LIMITS["failure_receipt_bytes"], "FAILURE_CAP")
    return failure


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", action="store_true")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--approval-sha256")
    parser.add_argument("--build", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--diagnostic", choices=("run", "package", "local-readback", "select", "artifact", "artifact-worker"))
    parser.add_argument("--artifact-id", type=int)
    parser.add_argument("--artifact-sha256")
    args = parser.parse_args(argv)
    if args.diagnostic:
        if args.output is None or args.approval or args.approval_sha256 or args.packet:
            parser.error("Diagnostic requires a separate fresh output and no production allocation")
        source = diagnostic_authority(os.environ)
        if args.diagnostic == "run":
            return diagnostic_run(args.output)
        if args.diagnostic == "select":
            selected = select_diagnostic_upload(args.output)
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
                stream.write("path=" + str(selected) + "\nready=true\n")
            return 0
        if args.diagnostic in {"artifact", "artifact-worker"}:
            if isinstance(args.artifact_sha256, str) and args.artifact_sha256.startswith("sha256:"):
                args.artifact_sha256 = args.artifact_sha256[7:]
            if not args.artifact_id or not signing._hex(args.artifact_sha256):
                parser.error("Exact uploaded artifact identity required")
            if args.diagnostic == "artifact":
                return diagnostic_artifact(args.output, args.artifact_id, args.artifact_sha256)
            diagnostic_artifact_worker(args.output, args.artifact_id, args.artifact_sha256)
            return 0
        deadline = diagnostic_deadline(os.environ)
        if args.diagnostic == "package":
            if args.build is None:
                parser.error("Real source-bound Windows build required")
            output = cloud_dev.fresh_output(str(args.output))
            diagnostics = {}
            try:
                result = _package_unsigned({"source": source}, args.build, output, diagnostics,
                                           retain_setup=True, deadline=deadline)
            except BaseException as error:
                _write_diagnostic_json(output / "package-failure.json", failure_result(error, diagnostics))
                raise
            diagnostic_authority(os.environ)
            _write_diagnostic_json(output / "retained-transport.json", result["transport"])
        else:
            result = read_retained_transport(args.output / "public/unsigned-package.zip", args.output / "local-readback", source)
            require(time.monotonic() < deadline, "LOCAL_READBACK_TIMEOUT")
            _write_diagnostic_json(args.output / "local-readback.json", result)
        return 0
    if args.packet:
        print(json.dumps(packet(), indent=2))
        return 0
    if not args.approval or not args.approval_sha256:
        parser.error("Exact separately approved allocation required")
    value = signing._json(args.approval, args.approval_sha256)
    verify_packet(value, os.environ)
    if args.build is None and args.output is None:
        print(json.dumps({"allocation_consistent": True, **FALSE_FLAGS}))
        return 0
    if args.build is None or args.output is None:
        parser.error("Build and fresh output required together")
    output = cloud_dev.fresh_output(str(args.output))
    diagnostics = {}
    try:
        result = package_product(value, args.build, output, diagnostics)
    except Exception as error:
        # Fixed categories plus bounded public metadata differences only.
        result = failure_result(error, diagnostics)
        if not (output / "public").exists():
            (output / "public").mkdir()
        (output / "failure.json").write_text(json.dumps(result) + "\n")
        make_failure_transport(output, result, diagnostics)
        print(json.dumps(result))
        return 1
    print(json.dumps({"schema": result["schema"], "passed": True, "transport": result["transport"], **FALSE_FLAGS}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps(failure_result(error)))
        raise SystemExit(1) from None

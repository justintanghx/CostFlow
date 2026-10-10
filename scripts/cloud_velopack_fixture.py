"""Disabled, owner-approved hosted Windows synthetic Velopack mechanics only.

No installation, candidate launch, signing, certificate/key or production calls.
The only network operation is the one exact public NuGet archive download.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from scripts import cloud_dev, cloud_release_assets
    from scripts import release_226_feed as feed
    from scripts import release_signing_preflight as signing
except ImportError:
    import cloud_dev
    import cloud_release_assets
    import release_226_feed as feed
    import release_signing_preflight as signing
from costflow.services.package_content import (  # noqa: E402
    PackageContentError,
    package_content_digest,
)

LOCK_NAME = "scripts/cloud_velopack_tool_lock.json"
FILES = {"scripts/cloud_velopack_fixture.py", LOCK_NAME, "scripts/cloud_dev.py",
         "scripts/cloud_release_assets.py", "scripts/release_signing_preflight.py",
         "scripts/release_226_feed.py",
         "costflow/services/package_content.py", "scripts/fixtures/VelopackPackagingFixture.cs"}
ACTIVATION = {"event": "push", "ref": "refs/heads/cloud/velopack-fixture-activation-v3",
              "new_branch_only": True, "max_runs": 1, "max_attempts": 1,
              "allow_ref_recreation": False, "main_change": False}
LIMITS = {"max_minutes": 10, "tool_download_bytes": 134217728, "generated_bytes": 134217728,
          "tool_extracted_bytes": 67108864,
          "fixture_blob_bytes": 2097152, "pack_calls": 2, "patch_calls": 1,
          "command_timeout_seconds": 120, "artifact_files": 1, "artifact_bytes": 131072,
          "artifact_retention_days": 1, "max_incremental_usd": 0}
PACKAGE_ID, MAIN_EXE = "CostFlowPackagingFixture", "Fixture.exe"
VERSIONS = ("0.0.1", "0.0.2")
SOURCE_COMMIT = "f2edcbcafb81da5b3c884aaea330e225ad91d8b6"
TOOL_URL = "https://api.nuget.org/v3-flatcontainer/vpk/1.2.0/vpk.1.2.0.nupkg"
PUBLIC_FLAGS = {**signing._disabled(), "signing_performed": False, "trust_store_changed": False,
                "key_operations_performed": False, "installer_executed": False,
                "fixture_executed": False, "product_code_used": False, "production_data_used": False,
                "product_release_qualified": False, "real_signing_qualified": False,
                "inno_full_setup_qualified": False}
FAILURE_CODES = {
    'PAYLOAD_PACK_BAKED_VERSION',
    'PAYLOAD_PACK_DOTNET',
    'PAYLOAD_PACK_FEED',
    'PAYLOAD_PACK_FEED_IDENTITY',
    'PAYLOAD_PACK_HOST',
    'PAYLOAD_PACK_INVENTORY',
    'PAYLOAD_PACK_MUTATED_INPUT',
    'PAYLOAD_PACK_OUTPUT',
    'PAYLOAD_PACK_PACKAGE_CAP',
    'PAYLOAD_PACK_READBACK_DRIFT',
    'PAYLOAD_PACK_ROOT',
    'PAYLOAD_PACK_RUNTIME',
    'PAYLOAD_PACK_TOOL_DRIFT',
    'PAYLOAD_PACK_VERSION',
    'PAYLOAD_PACK_WRAPPER_PLAN',
    'FEED_ASSETS_REQUIRED',
    'FEED_ASSET_OBJECT_REQUIRED',
    'FEED_DUPLICATE_IDENTITIES',
    'FEED_DUPLICATE_NAMES',
    'FEED_FILE_MISSING',
    'FEED_FILE_UNREADABLE',
    'FEED_LOCAL_FILE_REJECTED',
    'FEED_MATCH_COUNT_REJECTED',
    'FEED_MATCH_NAME_REJECTED',
    'FEED_MATCH_SHA1_REJECTED',
    'FEED_MATCH_SHA256_REJECTED',
    'FEED_MATCH_SIZE_REJECTED',
    'FEED_NAME_REJECTED',
    'FEED_PACKAGE_ID_REJECTED',
    'FEED_SHA1_FORMAT_REJECTED',
    'FEED_SHA256_FORMAT_REJECTED',
    'FEED_SIZE_REJECTED',
    'FEED_TYPE_REJECTED',
    'FEED_VERSION_REJECTED',
    'FILE_ACCESS_DENIED',
    'FILE_HARDLINK_REFUSED',
    'FILE_IO_ERROR',
    'FILE_LINK_REFUSED',
    'FILE_MISSING',
    'FILE_NOT_REGULAR',
    'FIXTURE_ACTIVATION_REJECTED',
    'FIXTURE_APPROVAL_FIELDS_REJECTED',
    'FIXTURE_APPROVAL_FILES_REJECTED',
    'FIXTURE_APPROVAL_SOURCE_REJECTED',
    'FIXTURE_APPROVAL_SPEND_REJECTED',
    'FIXTURE_APPROVAL_VALUE_REJECTED',
    'FIXTURE_ARCHIVE_HASH_REJECTED',
    'FIXTURE_ARCHIVE_LENGTH_REJECTED',
    'FIXTURE_COMMAND_EXIT_REJECTED',
    'FIXTURE_COMMAND_LOG_CAP',
    'FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED',
    'FIXTURE_CONTENT_TYPES_DESCRIPTOR_REJECTED',
    'FIXTURE_CONTENT_TYPES_ROOT_REJECTED',
    'FIXTURE_CONTENT_TYPES_VALUE_REJECTED',
    'FIXTURE_CONTENT_TYPES_XML_REJECTED',
    'FIXTURE_CONTEXT_FIELDS_REJECTED',
    'FIXTURE_CONTEXT_VALUE_REJECTED',
    'FIXTURE_DEPENDENCIES_JSON_REJECTED',
    'FIXTURE_DEPENDENCIES_SIZE_REJECTED',
    'FIXTURE_DNS_FAILED',
    'FIXTURE_DOTNET_NOT_FOUND',
    'FIXTURE_DOWNLOAD_BYTE_CAP',
    'FIXTURE_DOWNLOAD_CONTENT_LENGTH_REJECTED',
    'FIXTURE_DOWNLOAD_DEADLINE',
    'FIXTURE_DOWNLOAD_HASH_REJECTED',
    'FIXTURE_DOWNLOAD_HTTP_STATUS',
    'FIXTURE_DOWNLOAD_LENGTH_REJECTED',
    'FIXTURE_DOWNLOAD_URL_REJECTED',
    'FIXTURE_ENCODING_INVALID',
    'FIXTURE_EXTRACTED_MEMBER_HASH_REJECTED',
    'FIXTURE_EXTRACTED_MEMBER_LENGTH_REJECTED',
    'FIXTURE_EXTRACTION_MEMBER_CAP',
    'FIXTURE_EXTRACTION_TOTAL_CAP',
    'FIXTURE_FEED_BYTES_CAP',
    'FIXTURE_FEED_COVERAGE_REJECTED',
    'FIXTURE_FILE_ACCESS_DENIED',
    'FIXTURE_FILE_MISSING',
    'FIXTURE_FINAL_CASE_DIFFER',
    'FIXTURE_FINAL_DELTA_HASH_DIFFER',
    'FIXTURE_FINAL_FEED_HASH_DIFFER',
    'FIXTURE_FINAL_RECONSTRUCTED_CONTENT_DIFFER',
    'FIXTURE_FINAL_RECONSTRUCTED_HASH_DIFFER',
    'FIXTURE_FINAL_TOOL_ARCHIVE_HASH_DIFFER',
    'FIXTURE_FULL_COVERAGE_REJECTED',
    'FIXTURE_GENERATED_BYTES_CAP',
    'FIXTURE_HOST_CHANGED',
    'FIXTURE_HOST_CONTEXT_REJECTED',
    'FIXTURE_HOST_FILE_REJECTED',
    'FIXTURE_HOST_PATH_REJECTED',
    'FIXTURE_INPUT_MUTATED',
    'FIXTURE_IO_FAILED',
    'FIXTURE_JSON_INVALID',
    'FIXTURE_LOCK_DRIFT',
    'FIXTURE_LOCK_MEMBERS_REJECTED',
    'FIXTURE_LOCK_MEMBER_PIN_REJECTED',
    'FIXTURE_LOCK_PACKAGE_REJECTED',
    'FIXTURE_LOCK_SCHEMA_REJECTED',
    'FIXTURE_METADATA_BYTES_CAP',
    'FIXTURE_NET8_RUNTIME_MISSING',
    'FIXTURE_NETWORK_FAILED',
    'FIXTURE_NUSPEC_SIZE_REJECTED',
    'FIXTURE_NUSPEC_XML_REJECTED',
    'FIXTURE_OUTPUT_EXISTS',
    'FIXTURE_OUTPUT_PATH_REJECTED',
    'FIXTURE_PACKAGE_ARCH_REJECTED',
    'FIXTURE_PACKAGE_ID_REJECTED',
    'FIXTURE_PACKAGE_MAIN_REJECTED',
    'FIXTURE_PACKAGE_METADATA_MISSING',
    'FIXTURE_PACKAGE_NUSPEC_BYTES_DIFFER',
    'FIXTURE_PACKAGE_NUSPEC_IDENTITY_REJECTED',
    'FIXTURE_PACKAGE_NUSPEC_SIZE_REJECTED',
    'FIXTURE_PACKAGE_NUSPEC_XML_REJECTED',
    'FIXTURE_PACKAGE_OS_REJECTED',
    'FIXTURE_PACKAGE_RID_REJECTED',
    'FIXTURE_PACKAGE_VERSION_REJECTED',
    'FIXTURE_RECEIPT_BYTES_CAP',
    'FIXTURE_RECONSTRUCTED_CONTENT_DIFFER',
    'FIXTURE_RECONSTRUCTED_OUTPUT_EXISTS',
    'FIXTURE_RELATIONSHIPS_MANIFEST_REJECTED',
    'FIXTURE_RELATIONSHIPS_ROOT_REJECTED',
    'FIXTURE_RELATIONSHIPS_XML_REJECTED',
    'FIXTURE_RUNTIME_JSON_REJECTED',
    'FIXTURE_RUN_ID_REJECTED',
    'FIXTURE_SOURCE_HASH_REJECTED',
    'FIXTURE_TIMEOUT',
    'FIXTURE_TLS_CERTIFICATE_REJECTED',
    'FIXTURE_TLS_FAILED',
    'FIXTURE_TOOL_DEPENDENCIES_REJECTED',
    'FIXTURE_TOOL_LAYOUT_MISSING',
    'FIXTURE_TOOL_RUNTIME_REJECTED',
    'FIXTURE_TOOL_SOURCE_REJECTED',
    'FIXTURE_TOOL_VERSION_REJECTED',
    'FIXTURE_UNCLASSIFIED_CODE',
    'FIXTURE_UNEXPECTED_EXCEPTION',
    'FIXTURE_UNEXPECTED_KEY',
    'FIXTURE_UNEXPECTED_RUNTIME',
    'FIXTURE_UNEXPECTED_TYPE',
    'FIXTURE_UNEXPECTED_VALUE',
    'FIXTURE_UPDATER_BYTES_DIFFER',
    'FIXTURE_VPK_COMMAND_CONTRACT_REJECTED',
    'FIXTURE_WRAPPER_COPY_HASH_DIFFER',
    'FIXTURE_ZIP_INVALID',
    'INVENTORY_BYTES_CAP',
    'INVENTORY_COUNT_CAP',
    'INVENTORY_COUNT_REJECTED',
    'INVENTORY_DESCRIPTOR_REJECTED',
    'INVENTORY_DEVICE_PATH_REJECTED',
    'INVENTORY_FILE_HASH_DIFFER',
    'INVENTORY_FILE_LENGTH_DIFFER',
    'INVENTORY_FILE_MISSING',
    'INVENTORY_FILE_UNAPPROVED',
    'INVENTORY_HASH_REJECTED',
    'INVENTORY_LINK_REJECTED',
    'INVENTORY_PATH_COLLISION',
    'INVENTORY_PATH_REJECTED',
    'INVENTORY_ROOT_REJECTED',
    'INVENTORY_SIZE_REJECTED',
    'JSON_DEPTH_LIMIT',
    'JSON_DUPLICATE_FIELD',
    'JSON_ENCODING',
    'JSON_HASH_FORMAT',
    'JSON_NONFINITE_NUMBER',
    'JSON_OBJECT_REQUIRED',
    'JSON_SHA256_MISMATCH',
    'JSON_SIZE_LIMIT',
    'JSON_SYNTAX',
    'PACKAGED_ADDITION_OVERLAP',
    'PACKAGED_ADDITION_PRIVATE_OR_EXECUTABLE',
    'PACKAGED_BYTES_CAP',
    'PACKAGED_GENERATED_PAYLOAD_MISSING',
    'PACKAGED_LAYOUT_REJECTED',
    'PACKAGED_MAIN_EXE_REJECTED',
    'PACKAGED_MEMBER_BYTES',
    'PACKAGED_MEMBER_LENGTH',
    'PACKAGED_METADATA_PATH_REJECTED',
    'PACKAGED_PORTABLE_MARKER_REJECTED',
    'PACKAGED_RECEIPT_REJECTED',
    'PACKAGED_TREE_PATH_COVERAGE',
    'PACKAGE_CHANGED_DURING_READBACK',
    'PACKAGE_ENTRY_SPECIAL',
    'PACKAGE_FILE_DIRECTORY_COLLISION',
    'PACKAGE_MEMBER_COUNT_CAP',
    'PACKAGE_MEMBER_ENCRYPTED',
    'PACKAGE_MEMBER_INCOMPLETE',
    'PACKAGE_MEMBER_SIZE_CHANGED',
    'PACKAGE_PATH_COLLISION',
    'PACKAGE_PATH_NORMALIZED',
    'PACKAGE_PATH_UNSAFE',
    'PACKAGE_UNPACKED_BYTES_CAP',
    'PRIVATE_MATERIAL_REFUSED',
    'PUBLIC_CA_BYTES_CAP',
    'PUBLIC_CA_CONTENT_REJECTED',
    'PUBLIC_CA_DECODE_REJECTED',
    'PUBLIC_FILE_DESCRIPTOR_REJECTED',
    'PUBLIC_FILE_HASH_DIFFER',
    'PUBLIC_FILE_LENGTH_DIFFER',
    'PUBLIC_FILE_READ',
    'PUBLIC_FILE_SIZE_LIMIT',
    'PUBLIC_FILE_UNAVAILABLE',
    'SOURCE_ATTEMPT_REJECTED',
    'SOURCE_COMMIT_TREE_DIFFER',
    'SOURCE_DIRTY_REJECTED',
    'SOURCE_PIN_FORMAT_REJECTED',
    'VELOPACK_SETUP_BOUNDS_REJECTED',
    'VELOPACK_SETUP_BYTES_DIFFER',
    'VELOPACK_SETUP_CHANGED_DURING_READBACK',
    'VELOPACK_SETUP_HASH_CHANGED',
    'VELOPACK_SETUP_HEADER_REJECTED',
    'VELOPACK_SETUP_INPUT_REJECTED',
    'VELOPACK_SETUP_LENGTH_REJECTED',
    'VELOPACK_SETUP_OFFSET_REJECTED',
    'VELOPACK_SETUP_PACKAGE_HASH_CHANGED',
    'VELOPACK_SETUP_PE_HEADER_REJECTED',
    'VELOPACK_SETUP_RANGE_REJECTED',
}


def failure_code(error: Exception) -> str:
    """Fixed categories only; never serialize exception messages or URLs."""
    if isinstance(error, (signing.PreparationError, PackageContentError, feed.FeedReadbackError, cloud_dev.SourceBindingError, ValueError, RuntimeError)):
        code = getattr(error, "code", None)
        return code if isinstance(code, str) and code in FAILURE_CODES else "FIXTURE_UNCLASSIFIED_CODE"
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "FIXTURE_TLS_CERTIFICATE_REJECTED"
    if isinstance(reason, ssl.SSLError):
        return "FIXTURE_TLS_FAILED"
    if isinstance(reason, socket.gaierror):
        return "FIXTURE_DNS_FAILED"
    if isinstance(reason, (TimeoutError, subprocess.TimeoutExpired)):
        return "FIXTURE_TIMEOUT"
    if isinstance(reason, FileExistsError):
        return "FIXTURE_OUTPUT_EXISTS"
    if isinstance(reason, FileNotFoundError):
        return "FIXTURE_FILE_MISSING"
    if isinstance(reason, PermissionError):
        return "FIXTURE_FILE_ACCESS_DENIED"
    if isinstance(reason, zipfile.BadZipFile):
        return "FIXTURE_ZIP_INVALID"
    if isinstance(reason, json.JSONDecodeError):
        return "FIXTURE_JSON_INVALID"
    if isinstance(reason, UnicodeError):
        return "FIXTURE_ENCODING_INVALID"
    if isinstance(error, urllib.error.URLError):
        return "FIXTURE_NETWORK_FAILED"
    if isinstance(reason, OSError):
        return "FIXTURE_IO_FAILED"
    return {KeyError: "FIXTURE_UNEXPECTED_KEY", TypeError: "FIXTURE_UNEXPECTED_TYPE",
            ValueError: "FIXTURE_UNEXPECTED_VALUE", RuntimeError: "FIXTURE_UNEXPECTED_RUNTIME"}.get(
                type(reason), "FIXTURE_UNEXPECTED_EXCEPTION")


def failure_numbers(error: Exception) -> dict:
    """Only numeric OS/TLS categories; never exception text or filename."""
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return {name: value for name in ("errno", "winerror", "verify_code")
            if type(value := getattr(reason, name, None)) is int}


def host_identity(path: Path) -> dict:
    """Observe shared OS tools read-only; owning a system hardlink is unnecessary.

    Owned inputs/outputs still use the retained strict signing validators.
    This never writes, replaces, deletes or acquires ownership of the host file.
    """
    signing._require(path.is_absolute() and path.suffix.lower() == ".exe"
        and not any(item.is_symlink() or item.is_junction()
        for item in (path, *path.parents)), "Ordinary absolute host path required", "FIXTURE_HOST_PATH_REJECTED")
    before = path.stat()
    signing._require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= signing.MAX_BYTES,
                     "Bounded regular host executable required", "FIXTURE_HOST_FILE_REJECTED")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.stat()
    signing._require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
        "Host file changed during observation", "FIXTURE_HOST_CHANGED")
    return {"sha256": digest, "bytes": after.st_size, "hardlinks": after.st_nlink,
            "observed_only": True, "ownership_required": False}


def verify_approval(approval: dict, context: dict, root: Path) -> dict:
    signing._require(set(approval) == {"schema", "enabled", "repository", "owner", "job", "runner",
        "implementation", "files", "activation", "limits", "fixture", "zero_spend"}, "Fixture approval fields differ", "FIXTURE_APPROVAL_FIELDS_REJECTED")
    for name, expected in {"schema": "costflow.velopack_fixture_approval.v1", "enabled": True,
        "repository": signing.REPOSITORY, "owner": "justintanghx", "job": "velopack_fixture",
        "runner": "windows-2025", "activation": ACTIVATION, "limits": LIMITS,
        "fixture": {"package_id": PACKAGE_ID, "main_exe": MAIN_EXE, "versions": list(VERSIONS),
                    "runtime": "win-x64", "unsigned": True, "skip_app_check": True, "install": False}}.items():
        signing._require(signing._same(approval[name], expected), "Exact bounded fixture approval required", "FIXTURE_APPROVAL_VALUE_REJECTED")
    implementation = approval["implementation"]
    signing._require(isinstance(implementation, dict) and set(implementation) == {"commit", "tree"}
        and all(signing._hex(value, 40) for value in implementation.values()), "Frozen fixture source required", "FIXTURE_APPROVAL_SOURCE_REJECTED")
    spend = approval["zero_spend"]
    signing._require(isinstance(spend, dict) and set(spend) == {"approved", "evidence_sha256"}
        and spend["approved"] is True and signing._hex(spend["evidence_sha256"]), "Parent-confirmed zero-spend evidence required", "FIXTURE_APPROVAL_SPEND_REJECTED")
    signing._require(set(context) == {"repository", "event", "actor", "triggering_actor", "attempt",
        "job", "ref", "workflow_sha", "activation_sha", "push", "hosted", "os", "implementation"}, "Fixture context differs", "FIXTURE_CONTEXT_FIELDS_REJECTED")
    for name, expected in {"repository": signing.REPOSITORY, "event": "push", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "job": "velopack_fixture", "ref": ACTIVATION["ref"],
        "hosted": "github-hosted", "os": "Windows", "implementation": implementation}.items():
        signing._require(signing._same(context[name], expected), "Owner first hosted Windows push required", "FIXTURE_CONTEXT_VALUE_REJECTED")
    activation = context["activation_sha"]
    signing._require(signing._hex(activation, 40) and context["workflow_sha"] == activation
        and signing._same(context["push"], {"created": True, "deleted": False, "forced": False,
                                          "before": "0" * 40, "after": activation}), "Fresh non-force activation required", "FIXTURE_ACTIVATION_REJECTED")
    signing._require(isinstance(approval["files"], dict) and set(approval["files"]) == FILES,
                     "Complete fixture implementation file set required", "FIXTURE_APPROVAL_FILES_REJECTED")
    for name, digest in approval["files"].items():
        signing._require(signing._hex(digest) and signing._sha256(root / name) == digest, "Fixture source bytes differ", "FIXTURE_SOURCE_HASH_REJECTED")
    return {"approval_consistent": True, "external_spend_evidence_authenticated": False, **PUBLIC_FLAGS}


def validate_lock(lock: dict) -> None:
    signing._require(set(lock) == {"schema", "version", "publisher", "source_commit", "package", "members", "runtime", "signing_tools_extracted"}
        and lock["schema"] == "costflow.velopack_fixture_tool_lock.v1" and lock["version"] == "1.2.0"
        and lock["publisher"] == "Velopack Ltd" and lock["source_commit"] == SOURCE_COMMIT
        and lock["signing_tools_extracted"] is False, "Official locked vpk 1.2.0 required", "FIXTURE_LOCK_SCHEMA_REJECTED")
    package = lock["package"]
    signing._require(set(package) == {"url", "bytes", "sha256"} and package["url"] == TOOL_URL
        and type(package["bytes"]) is int and 0 < package["bytes"] <= LIMITS["tool_download_bytes"]
        and signing._hex(package["sha256"]), "Fixed public tool download required", "FIXTURE_LOCK_PACKAGE_REJECTED")
    signing._require(set(lock["members"]) == {"tools/net8.0/any/vpk.dll", "tools/net8.0/any/vpk.runtimeconfig.json",
        "vendor/setup.exe", "vendor/update.exe", "vendor/stub.exe", "vendor/zstd.exe"}, "Exact tool member pins required", "FIXTURE_LOCK_MEMBERS_REJECTED")
    for row in lock["members"].values():
        signing._require(set(row) == {"bytes", "sha256"} and type(row["bytes"]) is int
            and 0 < row["bytes"] <= 16777216 and signing._hex(row["sha256"]), "Tool member binding differs", "FIXTURE_LOCK_MEMBER_PIN_REJECTED")


def extract_locked_tool(package: Path, destination: Path, lock: dict, diagnostics: dict | None = None) -> Path:
    validate_lock(lock)
    signing._ordinary(package)
    signing._require(package.stat().st_size == lock["package"]["bytes"],
                     "Tool archive length differs", "FIXTURE_ARCHIVE_LENGTH_REJECTED")
    signing._require(signing._sha256(package) == lock["package"]["sha256"],
                     "Tool archive hash differs", "FIXTURE_ARCHIVE_HASH_REJECTED")
    package_content_digest(package)  # shared collision/link/path/size validation
    destination.mkdir()  # new path only; failed evidence retained
    extracted = 0
    with zipfile.ZipFile(package) as archive:
        required = set(lock["members"]) | {"vpk.nuspec", "tools/net8.0/any/vpk.deps.json"}
        missing = sorted(required - set(archive.namelist()))
        if diagnostics is not None:
            diagnostics["missing_required_members"] = missing
        signing._require(not missing, "Tool layout lacks a required member", "FIXTURE_TOOL_LAYOUT_MISSING")
        signing._require(archive.getinfo("vpk.nuspec").file_size <= 65536,
                         "Bounded tool NuSpec required", "FIXTURE_NUSPEC_SIZE_REJECTED")
        try:
            metadata = ET.fromstring(archive.read("vpk.nuspec")).find("{*}metadata")
        except ET.ParseError:
            raise signing.PreparationError("Tool NuSpec XML invalid", "FIXTURE_NUSPEC_XML_REJECTED") from None
        signing._require(metadata is not None and metadata.findtext("{*}id") == "vpk"
            and metadata.findtext("{*}version") == lock["version"],
            "Tool NuSpec identity differs", "FIXTURE_TOOL_VERSION_REJECTED")
        repository = metadata.find("{*}repository")
        signing._require(repository is not None and repository.get("commit") == SOURCE_COMMIT,
                         "Tool source commit differs", "FIXTURE_TOOL_SOURCE_REJECTED")
        try:
            runtime = json.loads(archive.read("tools/net8.0/any/vpk.runtimeconfig.json"))
        except ValueError:
            raise signing.PreparationError("Tool runtime JSON invalid", "FIXTURE_RUNTIME_JSON_REJECTED") from None
        signing._require(isinstance(runtime, dict) and isinstance(runtime.get("runtimeOptions"), dict)
            and runtime["runtimeOptions"].get("tfm") == "net8.0"
            and runtime["runtimeOptions"].get("framework") == {
                "name": "Microsoft.NETCore.App", "version": "8.0.0"},
            "Tool runtime configuration differs", "FIXTURE_TOOL_RUNTIME_REJECTED")
        signing._require(archive.getinfo("tools/net8.0/any/vpk.deps.json").file_size <= 1048576,
                         "Bounded dependency manifest required", "FIXTURE_DEPENDENCIES_SIZE_REJECTED")
        try:
            dependencies = json.loads(archive.read("tools/net8.0/any/vpk.deps.json"))
        except ValueError:
            raise signing.PreparationError("Tool dependency JSON invalid", "FIXTURE_DEPENDENCIES_JSON_REJECTED") from None
        signing._require(isinstance(dependencies, dict) and isinstance(dependencies.get("runtimeTarget"), dict)
            and dependencies["runtimeTarget"].get("name") == ".NETCoreApp,Version=v8.0"
            and isinstance(dependencies.get("libraries"), dict) and "vpk/1.2.0" in dependencies["libraries"],
            "Tool dependency layout differs", "FIXTURE_TOOL_DEPENDENCIES_REJECTED")
        observation = {"bytes": 0, "tool_version": lock["version"], "source_commit": SOURCE_COMMIT,
                       "runtime": "Microsoft.NETCore.App 8.0.0", "dependencies_present": True}
        if diagnostics is not None:
            diagnostics["extraction"] = observation
        for info in archive.infolist():
            name = info.filename
            if info.is_dir() or not (name.startswith("tools/net8.0/any/") or name in lock["members"]):
                continue
            if "/runtimes/" in name and "/runtimes/win-" not in name:
                continue
            extracted += info.file_size
            observation["bytes"] = extracted
            signing._require(info.file_size <= 16777216, "Tool extraction member cap exceeded", "FIXTURE_EXTRACTION_MEMBER_CAP")
            signing._require(extracted <= LIMITS["tool_extracted_bytes"], "Tool extraction total cap exceeded", "FIXTURE_EXTRACTION_TOTAL_CAP")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream, archive.open(info) as source:
                shutil.copyfileobj(source, stream, 1024 * 1024)
    for name, row in lock["members"].items():
        if diagnostics is not None:
            diagnostics["extraction"]["last_member_readback"] = name
        member = destination / name
        signing._ordinary(member)
        signing._require(member.stat().st_size == row["bytes"],
                         "Extracted tool member length differs", "FIXTURE_EXTRACTED_MEMBER_LENGTH_REJECTED")
        signing._require(signing._sha256(member) == row["sha256"],
                         "Extracted tool member hash differs", "FIXTURE_EXTRACTED_MEMBER_HASH_REJECTED")
    return destination / "tools/net8.0/any/vpk.dll"


def download_tool(destination: Path, lock: dict, diagnostics: dict | None = None, *, deadline: float | None = None) -> None:
    validate_lock(lock)
    acquisition_deadline = min(time.monotonic() + 120, deadline) if deadline is not None else time.monotonic() + 120
    signing._require(0 < acquisition_deadline - time.monotonic() <= 120, "Shared tool deadline exhausted", "FIXTURE_DOWNLOAD_DEADLINE")
    transport = cloud_release_assets.HttpTransport()  # redirects disabled; no Authorization header
    response = transport.open(TOOL_URL, {"Accept": "application/octet-stream"}, min(30, acquisition_deadline - time.monotonic()))
    try:
        observation = {"http_status": response.status, "bytes_received": 0,
                       "exact_url": response.geturl() == TOOL_URL}
        if diagnostics is not None:
            diagnostics["download"] = observation
        signing._require(response.status == 200, "Direct public tool response required", "FIXTURE_DOWNLOAD_HTTP_STATUS")
        signing._require(observation["exact_url"], "Exact public tool origin required", "FIXTURE_DOWNLOAD_URL_REJECTED")
        declared = response.headers.get("Content-Length")
        valid_declared = declared is None or (len(declared) <= 20 and declared.isascii() and declared.isdigit())
        observation["declared_bytes"] = int(declared) if declared is not None and valid_declared else None
        signing._require(valid_declared and (declared is None or observation["declared_bytes"] == lock["package"]["bytes"]),
            "Declared tool response length differs", "FIXTURE_DOWNLOAD_CONTENT_LENGTH_REJECTED")
        total, deadline = 0, acquisition_deadline
        with destination.open("xb") as stream:
            while True:
                signing._require(time.monotonic() < deadline, "Tool acquisition deadline exceeded", "FIXTURE_DOWNLOAD_DEADLINE")
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                observation["bytes_received"] = total
                signing._require(total <= lock["package"]["bytes"], "Tool acquisition byte cap exceeded", "FIXTURE_DOWNLOAD_BYTE_CAP")
                stream.write(chunk)
        signing._require(total == lock["package"]["bytes"], "Downloaded tool length differs", "FIXTURE_DOWNLOAD_LENGTH_REJECTED")
        signing._require(signing._sha256(destination) == lock["package"]["sha256"],
                         "Downloaded tool hash differs", "FIXTURE_DOWNLOAD_HASH_REJECTED")
        observation["archive_sha256_verified"] = True
    finally:
        response.close()


def child_environment(environ, *, derived_profile=None) -> dict:
    # Read only ordinary Windows process prerequisites, never a key/token value.
    names = ("SystemRoot", "WINDIR", "SystemDrive", "PATH", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
             "APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
    child = {name: environ[name] for name in names if name in environ}
    child.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1",
                 DOTNET_GENERATE_ASPNET_CERTIFICATE="false", DOTNET_NOLOGO="1", PYTHONDONTWRITEBYTECODE="1")
    if derived_profile is not None:
        from scripts.cloud_derived_package_owner import public_temp

        child["RUNNER_TEMP"] = public_temp(derived_profile)
    return child


def command(args: list[str], cwd: Path, env: dict, logs: Path, label: str,
            diagnostics: dict | None = None, *, timeout_seconds: int = 120,
            wrapper_context: dict | None = None) -> str:
    log = logs / (label + ".txt")
    with log.open("xb") as stream:
        try:
            if wrapper_context is None:
                completed = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                    stderr=subprocess.STDOUT, timeout=timeout_seconds, check=False)
                code = completed.returncode
            else:
                from scripts.cloud_wrapper_checkpoint import owned_command
                cleanup = {}
                try:
                    code = owned_command(args, cwd, env, stream, timeout_seconds,
                                         wrapper_context, cleanup)
                finally:
                    if diagnostics is not None:
                        diagnostics["owned_process_cleanup"] = cleanup
        except subprocess.TimeoutExpired:
            if diagnostics is not None:
                diagnostics.setdefault("commands", {})[label] = {"exit_code": None, "timed_out": True,
                    "timeout_seconds": timeout_seconds}
            raise
    if diagnostics is not None:
        diagnostics.setdefault("commands", {})[label] = {"exit_code": code,
                                                         "log_bytes": log.stat().st_size}
    signing._require(log.stat().st_size <= 1048576, "Tool command log cap exceeded", "FIXTURE_COMMAND_LOG_CAP")
    signing._require(code == 0, "Tool command failed", "FIXTURE_COMMAND_EXIT_REJECTED")
    return log.read_text(encoding="utf-8", errors="replace")


def locked_vpk_extension(name: str) -> str:
    """Match vpk 1.2.0 GetExtension/TrimStart/ToLower for public resource names.

    Unlike pathlib.suffix, .NET treats a leading-dot filename as an extension.
    The locked builder enumerates before creating its root XML and relationships;
    extensionless resources therefore add no Default descriptor.
    """
    leaf = name.rsplit("/", 1)[-1]
    extension = leaf.rpartition(".")[2] if "." in leaf else ""
    return extension.lower() if extension.strip() else ""


def validate_fixture_assets(payload: Path, full: Path, portable: Path, setup: Path, version: str,
                            update_sha256: str, diagnostics: dict | None = None, *,
                            package_id: str = PACKAGE_ID, main_exe: str = MAIN_EXE,
                            metadata_output: Path | None = None) -> dict:
    """Shared locked-vpk readback; the original synthetic caller keeps its defaults."""
    observation = {"version": version, "check": "full-archive"}
    if diagnostics is not None:
        diagnostics["readback"] = observation
    package_content_digest(full)
    observation["check"] = "payload-inventory"
    fixture = signing.inventory_rows(payload)
    expected = {row["path"]: row for row in fixture}
    stub = Path(main_exe).stem + "_ExecutionStub.exe"
    generated = {"Squirrel.exe", stub, "sq.version"}
    with zipfile.ZipFile(full) as archive:
        observation["check"] = "full-member-coverage"
        names = {row.filename for row in archive.infolist() if not row.is_dir()}
        metadata = {package_id + ".nuspec", "[Content_Types].xml", "_rels/.rels"}
        if "[Content_Types].xml" in names:
            signing._require(archive.getinfo("[Content_Types].xml").file_size <= 65536,
                             "Bounded package metadata required", "FIXTURE_METADATA_BYTES_CAP")
            raw_types = archive.read("[Content_Types].xml")
            observation["content_types_metadata"] = {"path": "[Content_Types].xml", "bytes": len(raw_types),
                "sha256": hashlib.sha256(raw_types).hexdigest()}
            if metadata_output is not None:
                # Full ZIP safety/CRC readback already passed. Retain only this
                # bounded public member, even if a later identity check fails.
                with (metadata_output / "[Content_Types].xml").open("xb") as stream:
                    stream.write(raw_types)
        signing._require(names == {"lib/app/" + name for name in set(expected) | generated} | metadata,
                         "Fixture full package coverage differs", "FIXTURE_FULL_COVERAGE_REJECTED")
        observation["check"] = "nuspec-size"
        signing._require(archive.getinfo(package_id + ".nuspec").file_size <= 65536,
                         "Bounded fixture NuSpec required", "FIXTURE_PACKAGE_NUSPEC_SIZE_REJECTED")
        nuspec = archive.read(package_id + ".nuspec")
        observation["nuspec_sha256"] = hashlib.sha256(nuspec).hexdigest()
        observation["check"] = "nuspec-xml"
        try:
            node = ET.fromstring(nuspec).find("{*}metadata")
        except ET.ParseError:
            raise signing.PreparationError("Fixture NuSpec XML invalid", "FIXTURE_PACKAGE_NUSPEC_XML_REJECTED") from None
        signing._require(node is not None, "Fixture metadata required", "FIXTURE_PACKAGE_METADATA_MISSING")
        for field, expected_value, code in (
            ("id", package_id, "FIXTURE_PACKAGE_ID_REJECTED"),
            ("version", version, "FIXTURE_PACKAGE_VERSION_REJECTED"),
            ("os", "win", "FIXTURE_PACKAGE_OS_REJECTED"),
            ("rid", "win-x64", "FIXTURE_PACKAGE_RID_REJECTED"),
            ("machineArchitecture", "x64", "FIXTURE_PACKAGE_ARCH_REJECTED"),
            ("mainExe", main_exe, "FIXTURE_PACKAGE_MAIN_REJECTED"),
        ):
            observation["check"] = "nuspec-" + field
            signing._require(node.findtext("{*}" + field) == expected_value, "Fixture NuGet identity differs", code)
        observation["check"] = "inner-outer-nuspec"
        inner = archive.read("lib/app/sq.version")
        observation["sq_version_sha256"] = hashlib.sha256(inner).hexdigest()
        signing._require(inner == nuspec, "Fixture NuSpec bytes differ",
                         "FIXTURE_PACKAGE_NUSPEC_BYTES_DIFFER")
        for name in generated:
            observation["check"] = "generated-member"
            raw = archive.read("lib/app/" + name)
            expected[name] = {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        observation["check"] = "locked-updater"
        signing._require(expected["Squirrel.exe"]["sha256"] == update_sha256,
                         "Fixture updater differs from locked vendor bytes", "FIXTURE_UPDATER_BYTES_DIFFER")
        observation["check"] = "metadata-inventory"
        for name, code in (("[Content_Types].xml", "FIXTURE_CONTENT_TYPES_XML_REJECTED"),
                           ("_rels/.rels", "FIXTURE_RELATIONSHIPS_XML_REJECTED")):
            signing._require(archive.getinfo(name).file_size <= 65536,
                             "Bounded package metadata required", "FIXTURE_METADATA_BYTES_CAP")
            observation["check"] = "content-types" if name.startswith("[") else "relationships"
            raw_metadata = archive.read(name)
            try:
                xml = ET.fromstring(raw_metadata)
            except ET.ParseError:
                raise signing.PreparationError("Fixture metadata XML invalid", code) from None
            if name.startswith("["):
                ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
                signing._require(xml.tag == ns + "Types" and not xml.attrib,
                                 "Content types root differs", "FIXTURE_CONTENT_TYPES_ROOT_REJECTED")
                defaults = list(xml)
                signing._require(all(row.tag == ns + "Default" and set(row.attrib) == {"Extension", "ContentType"}
                    and not list(row) for row in defaults), "Content type descriptors differ", "FIXTURE_CONTENT_TYPES_DESCRIPTOR_REJECTED")
                extensions = [row.get("Extension") for row in defaults]
                payload_extensions = {locked_vpk_extension(item) for item in names - metadata
                                      if locked_vpk_extension(item)}
                required_extensions = payload_extensions | {"nuspec", "rels"}
                missing = sorted(required_extensions - set(extensions))
                extra = sorted(set(extensions) - required_extensions)
                duplicated = sorted({item for item in extensions if extensions.count(item) > 1})
                relationship_mime = "application/vnd.openxmlformats-package.relationships+xml"
                rels_rows = [row for row in defaults if row.get("Extension") == "rels"]
                # Locked vpk 1.2.0 prepends its relationship Default, then emits
                # every payload extension as application/octet. Its ZIP/NuSpec
                # consumers do not resolve OPC MIME descriptors. Preserve all
                # package/embedded Setup bytes; accept only that exact output.
                locked_rels_duplicate = (
                    "rels" in payload_extensions and duplicated == ["rels"] and len(rels_rows) == 2
                    and defaults[0] is rels_rows[0]
                    and rels_rows[0].get("ContentType") == relationship_mime
                    and rels_rows[1].get("ContentType") == "application/octet"
                )
                def public_extension(item):
                    if isinstance(item, str) and len(item) <= 64 and item.isascii() and not signing._inventory_path_reason("file." + item):
                        return {"extension": item}
                    return {"extension": None, "sha256": hashlib.sha256(str(item).encode()).hexdigest()}
                examples = []
                for item in sorted(names - metadata):
                    if locked_vpk_extension(item) in missing:
                        examples.append({**signing._inventory_diagnostic(item, "missing_content_type"),
                            "actual_bytes": archive.getinfo(item).file_size,
                            **public_extension(locked_vpk_extension(item))})
                        if len(examples) == 16:
                            break
                observation["content_types_difference"] = {
                    "rule": "locked-vpk-1.2.0-dotnet-extension-before-generated-metadata",
                    "required_count": len(required_extensions), "actual_count": len(extensions),
                    "missing_count": len(missing), "extra_count": len(extra), "duplicate_count": len(duplicated),
                    "missing": [public_extension(item) for item in missing[:16]],
                    "extra": [public_extension(item) for item in extra[:16]],
                    "duplicates": [public_extension(item) for item in duplicated[:16]],
                    "first_missing_members": examples, "sample_limit": 16,
                    "locked_producer_rels_pair_accepted": locked_rels_duplicate and not missing and not extra,
                }
                signing._require(not missing and not extra and (
                    locked_rels_duplicate if "rels" in payload_extensions else not duplicated),
                                 "Content type extensions differ", "FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED")
                signing._require(all(row.get("ContentType") == (
                    relationship_mime if row.get("Extension") == "rels" and (
                        not locked_rels_duplicate or row is rels_rows[0])
                    else "application/octet") for row in defaults),
                    "Content type values differ", "FIXTURE_CONTENT_TYPES_VALUE_REJECTED")
            else:
                ns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
                signing._require(xml.tag == ns + "Relationships" and not xml.attrib,
                                 "Relationships root differs", "FIXTURE_RELATIONSHIPS_ROOT_REJECTED")
                links = list(xml)
                signing._require(len(links) == 1 and links[0].tag == ns + "Relationship" and not list(links[0])
                    and links[0].attrib == {"Type": "http://schemas.microsoft.com/packaging/2010/07/manifest",
                        "Target": "/" + package_id + ".nuspec", "Id": "R1"},
                    "Manifest relationship differs", "FIXTURE_RELATIONSHIPS_MANIFEST_REJECTED")
        additions = [{"path": name, "bytes": archive.getinfo(name).file_size,
                      "sha256": hashlib.sha256(archive.read(name)).hexdigest()} for name in sorted(metadata)]
    receipt = {"files": list(expected.values())}
    observation["check"] = "full-tree"
    full_result = signing.verify_packaged_tree(receipt, full, "full_nupkg", additions, diagnostics=observation)
    observation["check"] = "portable-tree"
    portable_result = signing.verify_packaged_tree(receipt, portable, "velopack_portable", main_exe=main_exe,
                                                   diagnostics=observation)
    observation["check"] = "setup-bundle"
    setup_result = signing.verify_velopack_setup_bound(setup, full)
    observation["check"] = "complete"
    return {"fixture_files": fixture, "generated_stub_sha256": expected[stub]["sha256"],
            "generated_stub_signing_qualified": False, "full": full_result, "portable": portable_result, "setup": setup_result}


def pack_verified_payload(payload: Path, version: str, output: Path,
                          expected_inventory: list[dict], *, deadline: float | None = None,
                          wrapper_checkpoint: Path | None = None,
                          wrapper_checkpoint_sha256: str | None = None,
                          full_setup_checkpoint: Path | None = None,
                          full_setup_checkpoint_sha256: str | None = None,
                          full_setup_completion=None) -> dict:
    """One ephemeral pack of already verified bytes; no build, signing or installation.

    The caller authenticates the signing manifest and its complete inventory.
    This helper never treats the generated Setup/stub as signed product assets.
    """
    def remaining(cap):
        if deadline is None:
            return cap
        value = deadline - time.monotonic()
        signing._require(0 < value <= 1200, "Shared pack deadline exhausted", "FIXTURE_TIMEOUT")
        return min(cap, value)

    remaining(30)
    signing._require(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
                     and os.environ.get("RUNNER_OS") == "Windows"
                     and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                     and os.environ.get("GITHUB_RUN_ATTEMPT") == "1",
                     "One hosted native Windows pack only", "PAYLOAD_PACK_HOST")
    signing._require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", version or "") is not None,
                     "Exact package version required", "PAYLOAD_PACK_VERSION")
    payload, output = Path(payload).absolute(), Path(output).absolute()
    signing._require(payload.is_dir() and not any(p.is_symlink() or p.is_junction()
                     for p in (payload, *payload.parents)),
                     "Literal ordinary payload root required", "PAYLOAD_PACK_ROOT")
    payload = payload.resolve()
    scratch = Path(os.environ.get("RUNNER_TEMP", "")).absolute()
    signing._require(bool(os.environ.get("RUNNER_TEMP")) and ".." not in output.parts
                     and output != scratch and output.is_relative_to(scratch)
                     and not output.exists() and output.is_absolute()
                     and not output.is_relative_to(ROOT.resolve())
                     and not any(p.is_symlink() or p.is_junction() for p in (output, *output.parents)),
                     "Fresh external pack output required", "PAYLOAD_PACK_OUTPUT")
    before = signing.inventory_rows(payload)
    signing._require(before == expected_inventory and sum(row["bytes"] for row in before) <= 1073741824,
                     "Complete signed payload inventory required", "PAYLOAD_PACK_INVENTORY")
    signing._require((payload / "_internal/_baked_version.txt").read_text().strip() == version,
                     "Actual baked version differs", "PAYLOAD_PACK_BAKED_VERSION")
    wrapper = None
    from scripts.cloud_derived_package_owner import DerivedNativeOwner
    from scripts.cloud_wrapper_live_owner import PreparedNativeOwner

    live_owner = full_setup_completion if type(full_setup_completion) in (PreparedNativeOwner, DerivedNativeOwner) else None
    signing._require((full_setup_checkpoint is None) == (full_setup_checkpoint_sha256 is None),
                     "Exact optional Full Setup plan and SHA required", "PAYLOAD_PACK_FULL_PLAN")
    signing._require(full_setup_checkpoint is None or wrapper_checkpoint is not None,
                     "Full Setup requires the live signed inner wrapper pack", "PAYLOAD_PACK_FULL_ORDER")
    signing._require(full_setup_checkpoint is not None or full_setup_completion is None,
                     "Completion requires a fixed Full Setup policy", "PAYLOAD_PACK_FULL_COMPLETION")
    signing._require((wrapper_checkpoint is None) == (wrapper_checkpoint_sha256 is None),
                     "Exact optional wrapper plan and SHA required", "PAYLOAD_PACK_WRAPPER_PLAN")
    if wrapper_checkpoint is not None:
        from scripts import cloud_wrapper_checkpoint as checkpoint
        wrapper = checkpoint.prepare(wrapper_checkpoint, wrapper_checkpoint_sha256,
                                     payload, version, before, output, deadline=deadline, owner=live_owner)
    if full_setup_checkpoint is not None:
        from scripts import cloud_full_setup as full_setup
        full_setup.load_policy(full_setup_checkpoint, full_setup_checkpoint_sha256, wrapper)
        if live_owner is not None:
            signing._require(live_owner.full_policy == {"path": str(full_setup_checkpoint),
                **checkpoint.identity(Path(full_setup_checkpoint))}
                and live_owner.full_policy["sha256"] == full_setup_checkpoint_sha256,
                "Fixed live owner Full Setup policy differs", "PAYLOAD_PACK_FULL_POLICY")
        signing._require(callable(full_setup_completion), "Post-pack completion selection required",
                         "PAYLOAD_PACK_FULL_COMPLETION")
    lock = json.loads((ROOT / LOCK_NAME).read_text())
    validate_lock(lock)
    dotnet = shutil.which("dotnet.exe")
    signing._require(dotnet is not None, "Preinstalled .NET only", "PAYLOAD_PACK_DOTNET")
    output.mkdir()
    logs, packages = output / "logs", output / "packages"
    logs.mkdir()
    packages.mkdir()
    env = child_environment(os.environ, derived_profile=(live_owner.policy_descriptor
        if type(live_owner) is DerivedNativeOwner else None))
    wrapper_args = []
    if wrapper is not None:
        wrapper_args, wrapper_env = checkpoint.attach(wrapper)
        env.update(wrapper_env)
    runtimes = command([dotnet, "--list-runtimes"], output, env, logs, "runtimes", timeout_seconds=remaining(30))
    signing._require(any(row.startswith("Microsoft.NETCore.App 8.0.") for row in runtimes.splitlines()),
                     "Preinstalled .NET 8 required", "PAYLOAD_PACK_RUNTIME")
    archive = output / "vpk.nupkg"
    download_tool(archive, lock, deadline=deadline) if deadline is not None else download_tool(archive, lock)
    tool = extract_locked_tool(archive, output / "tool", lock)
    diagnostics = {}
    command([dotnet, str(tool), "pack", "--packId", "CostFlow", "--packVersion", version,
             "--packDir", str(payload), "--mainExe", "CostFlow.exe", "--runtime", "win-x64",
             "--outputDir", str(packages), "--packTitle", "CostFlow",
             "--packAuthors", "CostFlow Internal", "--skipVeloAppCheck", "--noDefaultExclude", *wrapper_args],
            output, env, logs, "pack", diagnostics,
            timeout_seconds=remaining(1200 if type(live_owner) is DerivedNativeOwner else 240),
            **({"wrapper_context": wrapper} if wrapper is not None else {}))
    signing._require(signing.inventory_rows(payload) == before,
                     "Packing changed signed payload", "PAYLOAD_PACK_MUTATED_INPUT")
    package_inventory = signing.inventory_rows(packages)
    signing._require(sum(row["bytes"] for row in package_inventory) <= 805306368,
                     "Ephemeral package cap exceeded", "PAYLOAD_PACK_PACKAGE_CAP")
    readback = validate_fixture_assets(payload, packages / f"CostFlow-{version}-full.nupkg",
        packages / "CostFlow-win-Portable.zip", packages / "CostFlow-win-Setup.exe", version,
        lock["members"]["vendor/update.exe"]["sha256"], diagnostics,
        package_id="CostFlow", main_exe="CostFlow.exe")
    from costflow.services.velopack_bridge import VelopackAsset

    feed_path = packages / "releases.win.json"
    feed_value = signing._json(feed_path, signing._sha256(feed_path))
    assets = feed_value.get("Assets")
    signing._require(isinstance(assets, list) and len(assets) == 1 and isinstance(assets[0], dict),
                     "One fresh full-package feed row required", "PAYLOAD_PACK_FEED")
    asset = VelopackAsset.from_dict(assets[0])
    signing._require(asset.package_id == "CostFlow" and asset.version == version and asset.asset_type == "Full"
                     and re.fullmatch(r"[0-9A-Fa-f]{40}", assets[0].get("SHA1", "")) is not None,
                     "Candidate feed identity differs", "PAYLOAD_PACK_FEED_IDENTITY")
    feed._require_matching_row([{**assets[0], "SHA1": assets[0]["SHA1"].upper(),
                                "SHA256": assets[0]["SHA256"].upper()}], version=version,
        package_type="Full", local=feed._local_identity(packages / f"CostFlow-{version}-full.nupkg"),
        expected_name=f"CostFlow-{version}-full.nupkg")
    for name, row in lock["members"].items():
        member = output / "tool" / name
        signing._ordinary(member)
        signing._require(member.stat().st_size == row["bytes"] and signing._sha256(member) == row["sha256"],
                         "Invoked tool member changed", "PAYLOAD_PACK_TOOL_DRIFT")
    signing._require(signing.inventory_rows(payload) == before
                     and signing.inventory_rows(packages) == package_inventory
                     and signing._sha256(archive) == lock["package"]["sha256"],
                     "Pack readback changed", "PAYLOAD_PACK_READBACK_DRIFT")
    remaining(1)
    wrapper_readback = checkpoint.finish(wrapper, packages) if wrapper is not None else None
    full_readback = None
    if full_setup_checkpoint is not None:
        # Expose a detached public seal only after finish proves this live run.
        # The fixed preflight policy is never edited to insert future identities.
        selected = full_setup_completion(json.loads(json.dumps(wrapper_readback)))
        completion_path = checkpoint.bound(selected)
        if live_owner is not None:
            full_setup.load_plan(full_setup_checkpoint, full_setup_checkpoint_sha256, wrapper,
                                 packages, wrapper_readback, completion_path, selected["sha256"])
            full_readback = live_owner.readback
        else:
            full_readback = full_setup.complete_full_setup(wrapper, packages, wrapper_readback,
                full_setup_checkpoint, full_setup_checkpoint_sha256, completion_path, selected["sha256"])
    remaining(1)
    return {"version": version, "pack_calls": 1, "patch_calls": 0,
            "packages": package_inventory, "readback": readback, "feed_sha256": signing._sha256(feed_path),
            "installer_executed": False, "generated_setup_signing_qualified": False,
            "release_qualified": False, "trust_store_changed": False, "private_key_used": live_owner is not None,
            **({"signing_performed": True, "native_owner_roles": ["stub", "setup", "full_setup"]}
               if live_owner is not None else {}),
            **({"wrapper_import": wrapper_readback} if wrapper_readback is not None else {}),
            **({"full_setup_import": full_readback} if full_readback is not None else {})}


def host_context(environ, implementation: dict) -> dict:
    event_path = Path(environ["GITHUB_EVENT_PATH"])
    event = signing._json(event_path, signing._sha256(event_path))
    names = {"repository": "GITHUB_REPOSITORY", "event": "GITHUB_EVENT_NAME", "actor": "GITHUB_ACTOR",
             "triggering_actor": "GITHUB_TRIGGERING_ACTOR", "job": "GITHUB_JOB", "ref": "GITHUB_REF",
             "workflow_sha": "GITHUB_WORKFLOW_SHA", "hosted": "RUNNER_ENVIRONMENT", "os": "RUNNER_OS"}
    return {**{key: environ[name] for key, name in names.items()}, "attempt": int(environ["GITHUB_RUN_ATTEMPT"]),
            "activation_sha": environ["GITHUB_SHA"],
            "implementation": {key: implementation[key] for key in ("commit", "tree")},
            "push": {key: event.get(key) for key in ("created", "deleted", "forced", "before", "after")}}


def run_fixture(approval: dict, approval_sha256: str, lock: dict, root: Path, environ) -> dict:
    signing._require(sys.platform == "win32" and environ.get("GITHUB_ACTIONS") == "true", "Hosted native Windows only", "FIXTURE_HOST_CONTEXT_REJECTED")
    implementation = cloud_dev.check_source(environ["FROZEN_PROBE_SHA"], environ["FROZEN_PROBE_TREE"], "1")
    verify_approval(approval, host_context(environ, implementation), root)
    signing._require(signing._same(lock, signing._json(root / LOCK_NAME, approval["files"][LOCK_NAME])),
                     "Tool lock changed before native execution", "FIXTURE_LOCK_DRIFT")
    validate_lock(lock)
    work = Path(environ["RUNNER_TEMP"]) / "costflow-velopack-fixture"
    signing._require(work.is_absolute() and not work.resolve().is_relative_to(root.resolve())
        and not any(path.is_symlink() or path.is_junction() for path in (work, *work.parents)), "New external fixture output required", "FIXTURE_OUTPUT_PATH_REJECTED")
    work.mkdir()
    public, logs = work / "public", work / "logs"
    public.mkdir()
    logs.mkdir()
    result = {"schema": "costflow.velopack_fixture_result.v1", "succeeded": False, "stage": "tool-download",
              "implementation": approval["implementation"], "approval_sha256": approval_sha256,
              "fixture_only": True, "patch_invoked": False, "cases": {},
              "native_velopack_mechanics_verified": False, "native_fixture_execution_performed": False,
              "native_vpk_invocation_attempted": False, "completed_pack_calls": 0, "diagnostics": {},
              **PUBLIC_FLAGS}
    result["run"] = {"id": environ["GITHUB_RUN_ID"], "attempt": int(environ["GITHUB_RUN_ATTEMPT"]),
                     "activation_sha": environ["GITHUB_SHA"], "workflow_sha": environ["GITHUB_WORKFLOW_SHA"]}
    signing._require(isinstance(result["run"]["id"], str) and result["run"]["id"].isdigit()
                     and int(result["run"]["id"]) > 0, "Public hosted run identity required", "FIXTURE_RUN_ID_REJECTED")
    try:
        package = work / "vpk.1.2.0.nupkg"
        diagnostics = result["diagnostics"]
        download_tool(package, lock, diagnostics)
        result["stage"] = "tool-extraction"
        vpk = extract_locked_tool(package, work / "tools", lock, diagnostics)
        compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
        result["stage"] = "dotnet-path"
        dotnet_name = shutil.which("dotnet")
        diagnostics["dotnet_found_on_path"] = dotnet_name is not None
        signing._require(dotnet_name is not None, "Preinstalled dotnet host unavailable", "FIXTURE_DOTNET_NOT_FOUND")
        dotnet = Path(dotnet_name)
        env = child_environment(environ)
        result["observed_host"] = {}
        result["stage"] = "dotnet-readback"
        result["observed_host"]["dotnet"] = host_identity(dotnet)
        result["stage"] = "compiler-readback"
        result["observed_host"]["compiler"] = host_identity(compiler)
        result["stage"] = "runtime-observation"
        result["native_fixture_execution_performed"] = True
        runtime = command([str(dotnet), "--list-runtimes"], work, env, logs, "runtimes", diagnostics)
        diagnostics["net8_runtime_present"] = any(line.startswith("Microsoft.NETCore.App 8.0.") for line in runtime.splitlines())
        signing._require(diagnostics["net8_runtime_present"], "Preinstalled .NET 8 runtime required", "FIXTURE_NET8_RUNTIME_MISSING")
        result["observed_host"]["runtime_output_sha256"] = hashlib.sha256(runtime.encode()).hexdigest()
        base = [str(dotnet), str(vpk), "--skip-updates", "--yes", "--legacyConsole"]
        result["stage"] = "vpk-command-contract"
        result["native_vpk_invocation_attempted"] = True
        help_text = command([*base, "pack", "-H"], work, env, logs, "pack-help", diagnostics)
        signing._require(all(token in help_text for token in ("--packId", "--skipVeloAppCheck", "--delta", "--runtime")), "Locked pack command contract differs", "FIXTURE_VPK_COMMAND_CONTRACT_REJECTED")
        result["tool_lock_sha256"] = signing._sha256(root / LOCK_NAME)
        result["tool_package_sha256"] = lock["package"]["sha256"]
        release = work / "releases"
        release.mkdir()
        version_paths = {}
        for index, version in enumerate(VERSIONS):
            result["fixture_version"] = version
            result["stage"] = "fixture-compilation"
            payload = work / ("payload-" + version)
            payload.mkdir()
            internal = payload / "_internal"
            internal.mkdir()
            args = [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/out:" + str(payload / MAIN_EXE)]
            if index == 0:
                args.append("/define:BASELINE")
            command([*args, str(root / "scripts/fixtures/VelopackPackagingFixture.cs")], work, env, logs, "compile-" + version, diagnostics)
            (internal / "_baked_version.txt").write_text(version, encoding="ascii")
            blob = bytearray(b"SYNTHETIC FIXTURE ONLY\n" * 100000)[:LIMITS["fixture_blob_bytes"]]
            if index:
                blob[1048576:1048600] = b"TARGET FIXTURE CHANGE!!!" + b"!"
            (internal / "blob.bin").write_bytes(blob)
            (internal / ("removed.txt" if index == 0 else "added.txt")).write_text("SYNTHETIC " + version)
            before = signing.inventory_rows(payload)
            result["stage"] = "fixture-pack"
            # v1.2.0 writes sq.version before inferring architecture. Pin x64
            # first so inner/outer NuSpec bytes describe the same fixture.
            command([*base, "pack", "--packId", PACKAGE_ID, "--packVersion", version, "--packDir", str(payload),
                "--mainExe", MAIN_EXE, "--runtime", "win-x64", "--outputDir", str(release), "--packTitle", Path(MAIN_EXE).stem,
                "--packAuthors", "TEST ONLY", "--delta", "BestSpeed", "--skipVeloAppCheck", "--noDefaultExclude"],
                work, env, logs, "pack-" + version, diagnostics)
            result["completed_pack_calls"] += 1
            result["stage"] = "fixture-payload-readback"
            signing._require(signing.inventory_rows(payload) == before, "Pack mutated fixture inputs", "FIXTURE_INPUT_MUTATED")
            full = release / f"{PACKAGE_ID}-{version}-full.nupkg"
            portable = release / f"{PACKAGE_ID}-win-Portable.zip"
            setup = release / f"{PACKAGE_ID}-win-Setup.exe"
            result["cases"][version] = validate_fixture_assets(payload, full, portable, setup, version,
                                                              lock["members"]["vendor/update.exe"]["sha256"], diagnostics)
            # vpk overwrites its unversioned wrapper names on the next pack.
            # Retain exact first outputs in this owned scratch, never rebuild.
            for label, path in (("portable", portable), ("setup", setup)):
                saved = work / (version + "-" + path.name)
                with saved.open("xb") as target, path.open("rb") as source:
                    shutil.copyfileobj(source, target)
                signing._require(signing._sha256(saved) == signing._sha256(path), "Fixture wrapper copy differs", "FIXTURE_WRAPPER_COPY_HASH_DIFFER")
                version_paths[(version, label)] = saved
        result["stage"] = "patch"
        baseline = release / f"{PACKAGE_ID}-{VERSIONS[0]}-full.nupkg"
        full = release / f"{PACKAGE_ID}-{VERSIONS[1]}-full.nupkg"
        delta = release / f"{PACKAGE_ID}-{VERSIONS[1]}-delta.nupkg"
        reconstructed = work / "reconstructed.nupkg"
        signing._ordinary(delta)
        feed_path = release / "releases.win.json"
        signing._ordinary(feed_path)
        signing._require(0 < feed_path.stat().st_size <= signing.MAX_JSON,
                         "Bounded fixture feed required", "FIXTURE_FEED_BYTES_CAP")
        rows = feed._load_feed(release / "releases.win.json", label="synthetic generated feed", package_id=PACKAGE_ID)
        for version, kind, path in ((VERSIONS[0], "Full", baseline), (VERSIONS[1], "Full", full),
                                    (VERSIONS[1], "Delta", delta)):
            feed._require_matching_row(rows, version=version, package_type=kind, local=feed._local_identity(path),
                                       expected_name=path.name)
        signing._require(len(rows) == 3, "Synthetic generated feed asset coverage differs", "FIXTURE_FEED_COVERAGE_REJECTED")
        result["feed_sha256"] = signing._sha256(release / "releases.win.json")
        signing._require(not reconstructed.exists(), "New native reconstructed output required", "FIXTURE_RECONSTRUCTED_OUTPUT_EXISTS")
        result["patch_invoked"] = True
        result["patch_exit_code"] = None
        command([str(work / "tools/vendor/update.exe"), "patch", "--old", str(baseline),
                 "--delta", str(delta), "--output", str(reconstructed)], work, env, logs, "patch", diagnostics)
        result["patch_exit_code"] = 0
        content = package_content_digest(reconstructed)
        signing._require(content == package_content_digest(full), "Native reconstructed payload differs", "FIXTURE_RECONSTRUCTED_CONTENT_DIFFER")
        result["delta"] = {"baseline_sha256": signing._sha256(baseline), "delta_sha256": signing._sha256(delta),
                           "target_sha256": signing._sha256(full), "reconstructed_sha256": signing._sha256(reconstructed),
                           "all_member_content": content, "all_members_match": True}
        result["stage"] = "final-payload-readback"
        for version in VERSIONS:
            reread = validate_fixture_assets(work / ("payload-" + version),
                release / f"{PACKAGE_ID}-{version}-full.nupkg", version_paths[(version, "portable")],
                version_paths[(version, "setup")], version, lock["members"]["vendor/update.exe"]["sha256"], diagnostics)
            for component in ("fixture_files", "generated_stub_sha256", "generated_stub_signing_qualified", "full", "portable", "setup"):
                diagnostics["readback"]["case_component"] = component
                signing._require(reread[component] == result["cases"][version][component],
                                 "Fixture inputs or outputs changed during final readback", "FIXTURE_FINAL_CASE_DIFFER")
        result["stage"] = "final-source-readback"
        final_source = cloud_dev.check_source(environ["FROZEN_PROBE_SHA"], environ["FROZEN_PROBE_TREE"], "1")
        verify_approval(approval, host_context(environ, final_source), root)
        result["stage"] = "final-tool-readback"
        for name, row in lock["members"].items():
            signing._bound_public_file({"path": str(work / "tools" / name), **row})
        signing._require(signing._sha256(package) == lock["package"]["sha256"], "Tool archive changed during native fixture", "FIXTURE_FINAL_TOOL_ARCHIVE_HASH_DIFFER")
        result["stage"] = "final-delta-readback"
        signing._require(signing._sha256(reconstructed) == result["delta"]["reconstructed_sha256"],
            "Reconstructed output hash changed", "FIXTURE_FINAL_RECONSTRUCTED_HASH_DIFFER")
        signing._require(package_content_digest(reconstructed) == content,
            "Reconstructed output content changed", "FIXTURE_FINAL_RECONSTRUCTED_CONTENT_DIFFER")
        signing._require(signing._sha256(delta) == result["delta"]["delta_sha256"],
            "Delta hash changed", "FIXTURE_FINAL_DELTA_HASH_DIFFER")
        signing._require(signing._sha256(release / "releases.win.json") == result["feed_sha256"],
            "Feed hash changed", "FIXTURE_FINAL_FEED_HASH_DIFFER")
        signing._require(sum(path.stat().st_size for path in work.rglob("*") if path.is_file()
                            and not path.is_relative_to(work / "tools") and path != package) <= LIMITS["generated_bytes"],
                         "Generated fixture byte cap exceeded", "FIXTURE_GENERATED_BYTES_CAP")
        result.update(succeeded=True, stage="complete", native_velopack_mechanics_verified=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        result["failure_code"] = failure_code(error)
        result["failure_numbers"] = failure_numbers(error)
    finally:
        raw = json.dumps(result, sort_keys=True, indent=2).encode()
        signing._require(len(raw) <= LIMITS["artifact_bytes"], "Public fixture receipt byte cap exceeded", "FIXTURE_RECEIPT_BYTES_CAP")
        with (public / "result.json").open("xb") as stream:
            stream.write(raw)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--approval-sha256", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    stage = "approval-readback"
    try:
        approval = signing._json(args.approval, args.approval_sha256)
        stage = "source-readback"
        implementation = cloud_dev.check_source(os.environ["FROZEN_PROBE_SHA"], os.environ["FROZEN_PROBE_TREE"], "1")
        stage = "approval-context"
        verify_approval(approval, host_context(os.environ, implementation), ROOT)
        stage = "tool-lock-readback"
        lock = signing._json(ROOT / LOCK_NAME, approval["files"][LOCK_NAME])
        validate_lock(lock)
        if not args.apply:
            print(json.dumps({"approval_consistent": True, "native_execution_performed": False, **PUBLIC_FLAGS}))
            return 0
        stage = "fixture-start"
        result = run_fixture(approval, args.approval_sha256, lock, ROOT, os.environ)
        print(json.dumps({"stage": result["stage"], "succeeded": result["succeeded"],
                         "failure_code": result.get("failure_code"), **PUBLIC_FLAGS}))
        return 0 if result["succeeded"] else 2
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        print(json.dumps({"stage": stage, "failure_code": failure_code(error),
                         "failure_numbers": failure_numbers(error), **PUBLIC_FLAGS}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

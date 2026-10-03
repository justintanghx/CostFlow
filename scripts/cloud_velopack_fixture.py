"""Disabled, owner-approved hosted Windows synthetic Velopack mechanics only.

No installation, candidate launch, signing, certificate/key or production calls.
The only network operation is the one exact public NuGet archive download.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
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
from costflow.services.package_content import package_content_digest  # noqa: E402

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
    "FILE_LINK_REFUSED", "FILE_HARDLINK_REFUSED", "FILE_NOT_REGULAR",
    "JSON_HASH_FORMAT", "JSON_SIZE_LIMIT", "JSON_SHA256_MISMATCH", "JSON_OBJECT_REQUIRED",
    "FIXTURE_LOCK_SCHEMA_REJECTED", "FIXTURE_LOCK_PACKAGE_REJECTED", "FIXTURE_LOCK_MEMBERS_REJECTED",
    "FIXTURE_LOCK_MEMBER_PIN_REJECTED", "FIXTURE_LOCK_DRIFT", "FIXTURE_HOST_CONTEXT_REJECTED",
    "FIXTURE_OUTPUT_PATH_REJECTED", "FIXTURE_HOST_PATH_REJECTED", "FIXTURE_HOST_FILE_REJECTED",
    "FIXTURE_HOST_CHANGED", "FIXTURE_TOOL_LAYOUT_MISSING", "FIXTURE_NUSPEC_SIZE_REJECTED",
    "FIXTURE_TOOL_VERSION_REJECTED", "FIXTURE_TOOL_SOURCE_REJECTED", "FIXTURE_TOOL_RUNTIME_REJECTED",
    "FIXTURE_TOOL_DEPENDENCIES_REJECTED", "FIXTURE_EXTRACTION_MEMBER_CAP", "FIXTURE_EXTRACTION_TOTAL_CAP",
    "FIXTURE_DEPENDENCIES_SIZE_REJECTED", "FIXTURE_DOWNLOAD_CONTENT_LENGTH_REJECTED",
    "FIXTURE_NUSPEC_XML_REJECTED", "FIXTURE_RUNTIME_JSON_REJECTED", "FIXTURE_DEPENDENCIES_JSON_REJECTED",
    "FIXTURE_ARCHIVE_LENGTH_REJECTED", "FIXTURE_ARCHIVE_HASH_REJECTED",
    "FIXTURE_EXTRACTED_MEMBER_LENGTH_REJECTED", "FIXTURE_EXTRACTED_MEMBER_HASH_REJECTED",
    "FIXTURE_DOWNLOAD_HTTP_STATUS", "FIXTURE_DOWNLOAD_URL_REJECTED", "FIXTURE_DOWNLOAD_DEADLINE",
    "FIXTURE_DOWNLOAD_BYTE_CAP", "FIXTURE_DOWNLOAD_LENGTH_REJECTED", "FIXTURE_DOWNLOAD_HASH_REJECTED",
    "FIXTURE_COMMAND_LOG_CAP", "FIXTURE_COMMAND_EXIT_REJECTED", "FIXTURE_DOTNET_NOT_FOUND",
    "FIXTURE_NET8_RUNTIME_MISSING", "FIXTURE_VPK_COMMAND_CONTRACT_REJECTED",
    "FIXTURE_INPUT_MUTATED", "FIXTURE_FULL_COVERAGE_REJECTED", "FIXTURE_PACKAGE_NUSPEC_SIZE_REJECTED",
    "FIXTURE_PACKAGE_NUSPEC_XML_REJECTED", "FIXTURE_PACKAGE_NUSPEC_IDENTITY_REJECTED",
    "FIXTURE_PACKAGE_NUSPEC_BYTES_DIFFER", "FIXTURE_UPDATER_BYTES_DIFFER",
    "PACKAGED_TREE_PATH_COVERAGE", "PACKAGED_MEMBER_LENGTH", "PACKAGED_MEMBER_BYTES",
    "PACKAGE_CHANGED_DURING_READBACK",
    "VELOPACK_SETUP_INPUT_REJECTED", "VELOPACK_SETUP_HEADER_REJECTED", "VELOPACK_SETUP_RANGE_REJECTED",
    "VELOPACK_SETUP_BYTES_DIFFER", "VELOPACK_SETUP_CHANGED_DURING_READBACK",
}


def failure_code(error: Exception) -> str:
    """Fixed categories only; never serialize exception messages or URLs."""
    if isinstance(error, signing.PreparationError):
        return error.code if error.code in FAILURE_CODES else "FIXTURE_PREDICATE_REJECTED"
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
    if isinstance(error, urllib.error.URLError):
        return "FIXTURE_NETWORK_FAILED"
    if isinstance(reason, OSError):
        return "FIXTURE_IO_FAILED"
    return "FIXTURE_PREDICATE_REJECTED"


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
        "implementation", "files", "activation", "limits", "fixture", "zero_spend"}, "Fixture approval fields differ")
    for name, expected in {"schema": "costflow.velopack_fixture_approval.v1", "enabled": True,
        "repository": signing.REPOSITORY, "owner": "justintanghx", "job": "velopack_fixture",
        "runner": "windows-2025", "activation": ACTIVATION, "limits": LIMITS,
        "fixture": {"package_id": PACKAGE_ID, "main_exe": MAIN_EXE, "versions": list(VERSIONS),
                    "runtime": "win-x64", "unsigned": True, "skip_app_check": True, "install": False}}.items():
        signing._require(signing._same(approval[name], expected), "Exact bounded fixture approval required")
    implementation = approval["implementation"]
    signing._require(isinstance(implementation, dict) and set(implementation) == {"commit", "tree"}
        and all(signing._hex(value, 40) for value in implementation.values()), "Frozen fixture source required")
    spend = approval["zero_spend"]
    signing._require(isinstance(spend, dict) and set(spend) == {"approved", "evidence_sha256"}
        and spend["approved"] is True and signing._hex(spend["evidence_sha256"]), "Parent-confirmed zero-spend evidence required")
    signing._require(set(context) == {"repository", "event", "actor", "triggering_actor", "attempt",
        "job", "ref", "workflow_sha", "activation_sha", "push", "hosted", "os", "implementation"}, "Fixture context differs")
    for name, expected in {"repository": signing.REPOSITORY, "event": "push", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "job": "velopack_fixture", "ref": ACTIVATION["ref"],
        "hosted": "github-hosted", "os": "Windows", "implementation": implementation}.items():
        signing._require(signing._same(context[name], expected), "Owner first hosted Windows push required")
    activation = context["activation_sha"]
    signing._require(signing._hex(activation, 40) and context["workflow_sha"] == activation
        and signing._same(context["push"], {"created": True, "deleted": False, "forced": False,
                                          "before": "0" * 40, "after": activation}), "Fresh non-force activation required")
    signing._require(isinstance(approval["files"], dict) and set(approval["files"]) == FILES,
                     "Complete fixture implementation file set required")
    for name, digest in approval["files"].items():
        signing._require(signing._hex(digest) and signing._sha256(root / name) == digest, "Fixture source bytes differ")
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


def download_tool(destination: Path, lock: dict, diagnostics: dict | None = None) -> None:
    validate_lock(lock)
    transport = cloud_release_assets.HttpTransport()  # redirects disabled; no Authorization header
    response = transport.open(TOOL_URL, {"Accept": "application/octet-stream"}, 30)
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
        total, deadline = 0, time.monotonic() + 120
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


def child_environment(environ) -> dict:
    # Read only ordinary Windows process prerequisites, never a key/token value.
    names = ("SystemRoot", "WINDIR", "SystemDrive", "PATH", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
             "APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
    child = {name: environ[name] for name in names if name in environ}
    child.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1",
                 DOTNET_GENERATE_ASPNET_CERTIFICATE="false", DOTNET_NOLOGO="1", PYTHONDONTWRITEBYTECODE="1")
    return child


def command(args: list[str], cwd: Path, env: dict, logs: Path, label: str,
            diagnostics: dict | None = None) -> str:
    log = logs / (label + ".txt")
    with log.open("xb") as stream:
        try:
            completed = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stream,
                stderr=subprocess.STDOUT, timeout=LIMITS["command_timeout_seconds"], check=False)
        except subprocess.TimeoutExpired:
            if diagnostics is not None:
                diagnostics.setdefault("commands", {})[label] = {"exit_code": None, "timed_out": True,
                    "timeout_seconds": LIMITS["command_timeout_seconds"]}
            raise
    if diagnostics is not None:
        diagnostics.setdefault("commands", {})[label] = {"exit_code": completed.returncode,
                                                         "log_bytes": log.stat().st_size}
    signing._require(log.stat().st_size <= 1048576, "Tool command log cap exceeded", "FIXTURE_COMMAND_LOG_CAP")
    signing._require(completed.returncode == 0, "Tool command failed", "FIXTURE_COMMAND_EXIT_REJECTED")
    return log.read_text(encoding="utf-8", errors="replace")


def validate_fixture_assets(payload: Path, full: Path, portable: Path, setup: Path, version: str, update_sha256: str) -> dict:
    package_content_digest(full)
    fixture = signing.inventory_rows(payload)
    expected = {row["path"]: row for row in fixture}
    generated = {"Squirrel.exe", "Fixture_ExecutionStub.exe", "sq.version"}
    with zipfile.ZipFile(full) as archive:
        names = {row.filename for row in archive.infolist() if not row.is_dir()}
        metadata = {PACKAGE_ID + ".nuspec", "[Content_Types].xml", "_rels/.rels"}
        signing._require(names == {"lib/app/" + name for name in set(expected) | generated} | metadata,
                         "Fixture full package coverage differs", "FIXTURE_FULL_COVERAGE_REJECTED")
        signing._require(archive.getinfo(PACKAGE_ID + ".nuspec").file_size <= 65536,
                         "Bounded fixture NuSpec required", "FIXTURE_PACKAGE_NUSPEC_SIZE_REJECTED")
        nuspec = archive.read(PACKAGE_ID + ".nuspec")
        try:
            node = ET.fromstring(nuspec).find("{*}metadata")
        except ET.ParseError:
            raise signing.PreparationError("Fixture NuSpec XML invalid", "FIXTURE_PACKAGE_NUSPEC_XML_REJECTED") from None
        signing._require(node is not None and node.findtext("{*}id") == PACKAGE_ID
                         and node.findtext("{*}version") == version
                         and node.findtext("{*}os") == "win" and node.findtext("{*}rid") == "win-x64"
                         and node.findtext("{*}machineArchitecture") == "x64"
                         and node.findtext("{*}mainExe") == MAIN_EXE,
                         "Fixture NuGet identity differs", "FIXTURE_PACKAGE_NUSPEC_IDENTITY_REJECTED")
        signing._require(archive.read("lib/app/sq.version") == nuspec, "Fixture NuSpec bytes differ",
                         "FIXTURE_PACKAGE_NUSPEC_BYTES_DIFFER")
        for name in generated:
            raw = archive.read("lib/app/" + name)
            expected[name] = {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        signing._require(expected["Squirrel.exe"]["sha256"] == update_sha256,
                         "Fixture updater differs from locked vendor bytes", "FIXTURE_UPDATER_BYTES_DIFFER")
        additions = [{"path": name, "bytes": archive.getinfo(name).file_size,
                      "sha256": hashlib.sha256(archive.read(name)).hexdigest()} for name in sorted(metadata)]
    receipt = {"files": list(expected.values())}
    full_result = signing.verify_packaged_tree(receipt, full, "full_nupkg", additions)
    portable_result = signing.verify_packaged_tree(receipt, portable, "velopack_portable", main_exe=MAIN_EXE)
    setup_result = signing.verify_velopack_setup_bound(setup, full)
    return {"fixture_files": fixture, "generated_stub_sha256": expected["Fixture_ExecutionStub.exe"]["sha256"],
            "generated_stub_signing_qualified": False, "full": full_result, "portable": portable_result, "setup": setup_result}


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
                     and int(result["run"]["id"]) > 0, "Public hosted run identity required")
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
                                                              lock["members"]["vendor/update.exe"]["sha256"])
            # vpk overwrites its unversioned wrapper names on the next pack.
            # Retain exact first outputs in this owned scratch, never rebuild.
            for label, path in (("portable", portable), ("setup", setup)):
                saved = work / (version + "-" + path.name)
                with saved.open("xb") as target, path.open("rb") as source:
                    shutil.copyfileobj(source, target)
                signing._require(signing._sha256(saved) == signing._sha256(path), "Fixture wrapper copy differs")
                version_paths[(version, label)] = saved
        result["stage"] = "patch"
        baseline = release / f"{PACKAGE_ID}-{VERSIONS[0]}-full.nupkg"
        full = release / f"{PACKAGE_ID}-{VERSIONS[1]}-full.nupkg"
        delta = release / f"{PACKAGE_ID}-{VERSIONS[1]}-delta.nupkg"
        reconstructed = work / "reconstructed.nupkg"
        signing._ordinary(delta)
        rows = feed._load_feed(release / "releases.win.json", label="synthetic generated feed", package_id=PACKAGE_ID)
        for version, kind, path in ((VERSIONS[0], "Full", baseline), (VERSIONS[1], "Full", full),
                                    (VERSIONS[1], "Delta", delta)):
            feed._require_matching_row(rows, version=version, package_type=kind, local=feed._local_identity(path),
                                       expected_name=path.name)
        signing._require(len(rows) == 3, "Synthetic generated feed asset coverage differs")
        result["feed_sha256"] = signing._sha256(release / "releases.win.json")
        signing._require(not reconstructed.exists(), "New native reconstructed output required")
        result["patch_invoked"] = True
        result["patch_exit_code"] = None
        command([str(work / "tools/vendor/update.exe"), "patch", "--old", str(baseline),
                 "--delta", str(delta), "--output", str(reconstructed)], work, env, logs, "patch", diagnostics)
        result["patch_exit_code"] = 0
        content = package_content_digest(reconstructed)
        signing._require(content == package_content_digest(full), "Native reconstructed payload differs")
        result["delta"] = {"baseline_sha256": signing._sha256(baseline), "delta_sha256": signing._sha256(delta),
                           "target_sha256": signing._sha256(full), "reconstructed_sha256": signing._sha256(reconstructed),
                           "all_member_content": content, "all_members_match": True}
        result["stage"] = "final-payload-readback"
        for version in VERSIONS:
            reread = validate_fixture_assets(work / ("payload-" + version),
                release / f"{PACKAGE_ID}-{version}-full.nupkg", version_paths[(version, "portable")],
                version_paths[(version, "setup")], version, lock["members"]["vendor/update.exe"]["sha256"])
            signing._require(reread == result["cases"][version], "Fixture inputs or outputs changed during final readback")
        result["stage"] = "final-source-readback"
        final_source = cloud_dev.check_source(environ["FROZEN_PROBE_SHA"], environ["FROZEN_PROBE_TREE"], "1")
        verify_approval(approval, host_context(environ, final_source), root)
        result["stage"] = "final-tool-readback"
        for name, row in lock["members"].items():
            signing._bound_public_file({"path": str(work / "tools" / name), **row})
        signing._require(signing._sha256(package) == lock["package"]["sha256"], "Tool archive changed during native fixture")
        result["stage"] = "final-delta-readback"
        signing._require(signing._sha256(reconstructed) == result["delta"]["reconstructed_sha256"]
            and package_content_digest(reconstructed) == content
            and signing._sha256(delta) == result["delta"]["delta_sha256"]
            and signing._sha256(release / "releases.win.json") == result["feed_sha256"],
            "Patch outputs/feed changed during final input rereads")
        signing._require(sum(path.stat().st_size for path in work.rglob("*") if path.is_file()
                            and not path.is_relative_to(work / "tools") and path != package) <= LIMITS["generated_bytes"],
                         "Generated fixture byte cap exceeded")
        result.update(succeeded=True, stage="complete", native_velopack_mechanics_verified=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        result["failure_code"] = failure_code(error)
        result["failure_numbers"] = failure_numbers(error)
    finally:
        raw = json.dumps(result, sort_keys=True, indent=2).encode()
        signing._require(len(raw) <= LIMITS["artifact_bytes"], "Public fixture receipt byte cap exceeded")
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

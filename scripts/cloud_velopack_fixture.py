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
import subprocess
import sys
import time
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
ACTIVATION = {"event": "push", "ref": "refs/heads/cloud/velopack-fixture-activation-v1",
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


def verify_approval(approval: dict, context: dict, root: Path) -> dict:
    signing._require(set(approval) == {"schema", "enabled", "repository", "owner", "job", "runner",
        "implementation", "files", "activation", "limits", "fixture", "zero_spend"}, "Fixture approval fields differ")
    for name, expected in {"schema": "costflow.velopack_fixture_approval.v1", "enabled": True,
        "repository": signing.REPOSITORY, "owner": "justintanghx", "job": "velopack_fixture",
        "runner": "windows-2025", "activation": ACTIVATION, "limits": LIMITS,
        "fixture": {"package_id": PACKAGE_ID, "main_exe": MAIN_EXE, "versions": list(VERSIONS),
                    "unsigned": True, "skip_app_check": True, "install": False}}.items():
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
        and lock["signing_tools_extracted"] is False, "Official locked vpk 1.2.0 required")
    package = lock["package"]
    signing._require(set(package) == {"url", "bytes", "sha256"} and package["url"] == TOOL_URL
        and type(package["bytes"]) is int and 0 < package["bytes"] <= LIMITS["tool_download_bytes"]
        and signing._hex(package["sha256"]), "Fixed public tool download required")
    signing._require(set(lock["members"]) == {"tools/net8.0/any/vpk.dll", "tools/net8.0/any/vpk.runtimeconfig.json",
        "vendor/setup.exe", "vendor/update.exe", "vendor/stub.exe", "vendor/zstd.exe"}, "Exact tool member pins required")
    for row in lock["members"].values():
        signing._require(set(row) == {"bytes", "sha256"} and type(row["bytes"]) is int
            and 0 < row["bytes"] <= 16777216 and signing._hex(row["sha256"]), "Tool member binding differs")


def extract_locked_tool(package: Path, destination: Path, lock: dict) -> Path:
    validate_lock(lock)
    signing._bound_public_file({"path": str(package), **{key: lock["package"][key] for key in ("bytes", "sha256")}})
    package_content_digest(package)  # shared collision/link/path/size validation
    destination.mkdir()  # new path only; failed evidence retained
    extracted = 0
    with zipfile.ZipFile(package) as archive:
        for info in archive.infolist():
            name = info.filename
            if info.is_dir() or not (name.startswith("tools/net8.0/any/") or name in lock["members"]):
                continue
            if "/runtimes/" in name and "/runtimes/win-" not in name:
                continue
            extracted += info.file_size
            signing._require(info.file_size <= 16777216, "Tool extraction member cap exceeded")
            signing._require(extracted <= LIMITS["tool_extracted_bytes"], "Tool extraction total cap exceeded")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream, archive.open(info) as source:
                shutil.copyfileobj(source, stream, 1024 * 1024)
    for name, row in lock["members"].items():
        signing._bound_public_file({"path": str(destination / name), **row})
    return destination / "tools/net8.0/any/vpk.dll"


def download_tool(destination: Path, lock: dict) -> None:
    validate_lock(lock)
    transport = cloud_release_assets.HttpTransport()  # redirects disabled; no Authorization header
    response = transport.open(TOOL_URL, {"Accept": "application/octet-stream"}, 30)
    try:
        signing._require(response.status == 200, "Direct public tool response required")
        total, deadline = 0, time.monotonic() + 120
        with destination.open("xb") as stream:
            while True:
                signing._require(time.monotonic() < deadline, "Tool acquisition deadline exceeded")
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                signing._require(total <= lock["package"]["bytes"], "Tool acquisition byte cap exceeded")
                stream.write(chunk)
        signing._require(total == lock["package"]["bytes"] and signing._sha256(destination) == lock["package"]["sha256"], "Downloaded tool identity differs")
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


def command(args: list[str], cwd: Path, env: dict, logs: Path, label: str) -> str:
    log = logs / (label + ".txt")
    with log.open("xb") as stream:
        completed = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stream,
            stderr=subprocess.STDOUT, timeout=LIMITS["command_timeout_seconds"], check=False)
    signing._require(log.stat().st_size <= 1048576 and completed.returncode == 0, "Bounded tool command failed")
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
                         "Fixture full package coverage differs")
        nuspec = archive.read(PACKAGE_ID + ".nuspec")
        import xml.etree.ElementTree as ET
        node = ET.fromstring(nuspec).find("{*}metadata")
        signing._require(node is not None and node.findtext("{*}id") == PACKAGE_ID
                         and node.findtext("{*}version") == version
                         and archive.read("lib/app/sq.version") == nuspec, "Fixture NuGet identity differs")
        for name in generated:
            raw = archive.read("lib/app/" + name)
            expected[name] = {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        signing._require(expected["Squirrel.exe"]["sha256"] == update_sha256, "Fixture updater differs from locked vendor bytes")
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
    signing._require(sys.platform == "win32" and environ.get("GITHUB_ACTIONS") == "true", "Hosted native Windows only")
    implementation = cloud_dev.check_source(environ["FROZEN_PROBE_SHA"], environ["FROZEN_PROBE_TREE"], "1")
    verify_approval(approval, host_context(environ, implementation), root)
    signing._require(signing._same(lock, signing._json(root / LOCK_NAME, approval["files"][LOCK_NAME])),
                     "Tool lock changed before native execution")
    validate_lock(lock)
    work = Path(environ["RUNNER_TEMP"]) / "costflow-velopack-fixture"
    signing._require(work.is_absolute() and not work.resolve().is_relative_to(root.resolve())
        and not any(path.is_symlink() or path.is_junction() for path in (work, *work.parents)), "New external fixture output required")
    work.mkdir()
    public, logs = work / "public", work / "logs"
    public.mkdir()
    logs.mkdir()
    result = {"schema": "costflow.velopack_fixture_result.v1", "succeeded": False, "stage": "tools",
              "implementation": approval["implementation"], "approval_sha256": approval_sha256,
              "fixture_only": True, "patch_invoked": False, "cases": {},
              "native_velopack_mechanics_verified": False, "native_fixture_execution_performed": False,
              **PUBLIC_FLAGS}
    result["run"] = {"id": environ["GITHUB_RUN_ID"], "attempt": int(environ["GITHUB_RUN_ATTEMPT"]),
                     "activation_sha": environ["GITHUB_SHA"], "workflow_sha": environ["GITHUB_WORKFLOW_SHA"]}
    signing._require(isinstance(result["run"]["id"], str) and result["run"]["id"].isdigit()
                     and int(result["run"]["id"]) > 0, "Public hosted run identity required")
    try:
        package = work / "vpk.1.2.0.nupkg"
        download_tool(package, lock)
        vpk = extract_locked_tool(package, work / "tools", lock)
        compiler = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
        dotnet = Path(shutil.which("dotnet") or "")
        env = child_environment(environ)
        result["observed_host"] = {"dotnet_sha256": signing._sha256(dotnet), "compiler_sha256": signing._sha256(compiler)}
        result["native_fixture_execution_performed"] = True
        runtime = command([str(dotnet), "--list-runtimes"], work, env, logs, "runtimes")
        signing._require(any(line.startswith("Microsoft.NETCore.App 8.0.") for line in runtime.splitlines()), "Preinstalled .NET 8 runtime required")
        result["observed_host"]["runtime_output_sha256"] = hashlib.sha256(runtime.encode()).hexdigest()
        base = [str(dotnet), str(vpk), "--skip-updates", "--yes", "--legacyConsole"]
        help_text = command([*base, "pack", "-H"], work, env, logs, "pack-help")
        signing._require(all(token in help_text for token in ("--packId", "--skipVeloAppCheck", "--delta")), "Locked pack command contract differs")
        result["tool_lock_sha256"] = signing._sha256(root / LOCK_NAME)
        result["tool_package_sha256"] = lock["package"]["sha256"]
        result["stage"] = "pack"
        release = work / "releases"
        release.mkdir()
        version_paths = {}
        for index, version in enumerate(VERSIONS):
            payload = work / ("payload-" + version)
            payload.mkdir()
            internal = payload / "_internal"
            internal.mkdir()
            args = [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/out:" + str(payload / MAIN_EXE)]
            if index == 0:
                args.append("/define:BASELINE")
            command([*args, str(root / "scripts/fixtures/VelopackPackagingFixture.cs")], work, env, logs, "compile-" + version)
            (internal / "_baked_version.txt").write_text(version, encoding="ascii")
            blob = bytearray(b"SYNTHETIC FIXTURE ONLY\n" * 100000)[:LIMITS["fixture_blob_bytes"]]
            if index:
                blob[1048576:1048600] = b"TARGET FIXTURE CHANGE!!!" + b"!"
            (internal / "blob.bin").write_bytes(blob)
            (internal / ("removed.txt" if index == 0 else "added.txt")).write_text("SYNTHETIC " + version)
            before = signing.inventory_rows(payload)
            command([*base, "pack", "--packId", PACKAGE_ID, "--packVersion", version, "--packDir", str(payload),
                "--mainExe", MAIN_EXE, "--outputDir", str(release), "--packTitle", "SYNTHETIC PACKAGING FIXTURE ONLY",
                "--packAuthors", "TEST ONLY", "--delta", "BestSpeed", "--skipVeloAppCheck", "--noDefaultExclude"],
                work, env, logs, "pack-" + version)
            signing._require(signing.inventory_rows(payload) == before, "Pack mutated fixture inputs")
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
                 "--delta", str(delta), "--output", str(reconstructed)], work, env, logs, "patch")
        result["patch_exit_code"] = 0
        content = package_content_digest(reconstructed)
        signing._require(content == package_content_digest(full), "Native reconstructed payload differs")
        result["delta"] = {"baseline_sha256": signing._sha256(baseline), "delta_sha256": signing._sha256(delta),
                           "target_sha256": signing._sha256(full), "reconstructed_sha256": signing._sha256(reconstructed),
                           "all_member_content": content, "all_members_match": True}
        for version in VERSIONS:
            reread = validate_fixture_assets(work / ("payload-" + version),
                release / f"{PACKAGE_ID}-{version}-full.nupkg", version_paths[(version, "portable")],
                version_paths[(version, "setup")], version, lock["members"]["vendor/update.exe"]["sha256"])
            signing._require(reread == result["cases"][version], "Fixture inputs or outputs changed during final readback")
        final_source = cloud_dev.check_source(environ["FROZEN_PROBE_SHA"], environ["FROZEN_PROBE_TREE"], "1")
        verify_approval(approval, host_context(environ, final_source), root)
        for name, row in lock["members"].items():
            signing._bound_public_file({"path": str(work / "tools" / name), **row})
        signing._require(signing._sha256(package) == lock["package"]["sha256"], "Tool archive changed during native fixture")
        signing._require(signing._sha256(reconstructed) == result["delta"]["reconstructed_sha256"]
            and package_content_digest(reconstructed) == content
            and signing._sha256(delta) == result["delta"]["delta_sha256"]
            and signing._sha256(release / "releases.win.json") == result["feed_sha256"],
            "Patch outputs/feed changed during final input rereads")
        signing._require(sum(path.stat().st_size for path in work.rglob("*") if path.is_file()
                            and not path.is_relative_to(work / "tools") and path != package) <= LIMITS["generated_bytes"],
                         "Generated fixture byte cap exceeded")
        result.update(succeeded=True, stage="complete", native_velopack_mechanics_verified=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired, zipfile.BadZipFile):
        result["failure_code"] = "FIXTURE_STAGE_FAILED"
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
    try:
        approval = signing._json(args.approval, args.approval_sha256)
        implementation = cloud_dev.check_source(os.environ["FROZEN_PROBE_SHA"], os.environ["FROZEN_PROBE_TREE"], "1")
        verify_approval(approval, host_context(os.environ, implementation), ROOT)
        lock = signing._json(ROOT / LOCK_NAME, approval["files"][LOCK_NAME])
        validate_lock(lock)
        if not args.apply:
            print(json.dumps({"approval_consistent": True, "native_execution_performed": False, **PUBLIC_FLAGS}))
            return 0
        result = run_fixture(approval, args.approval_sha256, lock, ROOT, os.environ)
        print(json.dumps({"stage": result["stage"], "succeeded": result["succeeded"], **PUBLIC_FLAGS}))
        return 0 if result["succeeded"] else 2
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        print(json.dumps({"failure_code": "FIXTURE_PREFLIGHT_FAILED", **PUBLIC_FLAGS}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""Bounded real-app unsigned packaging preparation; never sign, install or publish."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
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
from costflow.services.package_content import package_content_digest  # noqa: E402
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


def package_product(value: dict, build: Path, output: Path, diagnostics: dict | None = None) -> dict:
    """Reuse the actual cloud_dev builder and qualified locked-vpk readbacks."""
    verify_packet(value, os.environ)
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
    mechanics.download_tool(archive, lock)
    tool = mechanics.extract_locked_tool(archive, output / "tool", lock)
    dotnet = shutil.which("dotnet.exe")
    if dotnet is None:
        raise ProductError("UNSIGNED_PRODUCT_PREINSTALLED__NET_8_REQUIRED__NO_RUNTIME_INSTALLATION")
    logs = output / "logs"
    logs.mkdir()
    env = mechanics.child_environment(os.environ)
    host = mechanics.host_identity(Path(dotnet).resolve())
    runtimes = mechanics.command([dotnet, "--list-runtimes"], output, env, logs, "runtimes")
    if not any(line.startswith("Microsoft.NETCore.App 8.0.") for line in runtimes.splitlines()):
        raise ProductError("UNSIGNED_PRODUCT_PREINSTALLED__NET_8_REQUIRED__NO_RUNTIME_INSTALLATION")
    release = output / "packages"
    release.mkdir()
    if diagnostics is None:
        diagnostics = {}
    mechanics.command([dotnet, str(tool), "pack", "--packId", "CostFlow",
        "--packVersion", VERSION, "--packDir", str(payload), "--mainExe", "CostFlow.exe",
        "--runtime", "win-x64", "--outputDir", str(release), "--packTitle", "CostFlow",
        "--packAuthors", "CostFlow Internal", "--skipVeloAppCheck", "--noDefaultExclude"],
        output, env, logs, "pack", diagnostics, timeout_seconds=LIMITS["pack_timeout_seconds"])
    packages = signing.inventory_rows(release)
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
    result["transport"] = make_transport(public / "unsigned-product.zip", payload, source, metadata, rows)
    if signing.inventory_rows(release) != packages or signing._sha256(archive) != lock["package"]["sha256"]:
        raise ProductError("UNSIGNED_PRODUCT_TOOL_OR_PACKAGES_CHANGED_DURING_FINAL_READBACK")
    verify_packet(value, os.environ)
    signing._bound_public_file({"path": str(public / "unsigned-product.zip"), **result["transport"]})
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", action="store_true")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--approval-sha256")
    parser.add_argument("--build", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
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

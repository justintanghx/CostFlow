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
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costflow.services.package_content import package_content_digest  # noqa: E402
from scripts import cloud_dev  # noqa: E402
from scripts import cloud_velopack_fixture as mechanics  # noqa: E402
from scripts import release_226_feed as feed  # noqa: E402
from scripts import release_signing_preflight as signing  # noqa: E402

VERSION = "2.4.7-rc.1"
REF = "refs/heads/cloud/unsigned-product-activation-v1"
LIMITS = {"job_minutes": 40, "max_runs": 1, "max_attempts": 1,
          "pack_calls": 1, "patch_calls": 0, "payload_bytes": 1073741824,
          "package_total_bytes": 805306368, "source_archive_bytes": 134217728,
          "transport_bytes": 251658240, "upload_reserved_bytes": 253755392,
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


def packet() -> dict:
    """Measure public preparation pins from a clean committed checkout."""
    commit = cloud_dev.git_preflight(ROOT, "rev-parse", "HEAD", phase="product.commit").strip()
    tree = cloud_dev.git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="product.tree").strip()
    cloud_dev.check_source(commit, tree)
    cloud_dev.check_python()
    cloud_dev.check_locks()
    from costflow import __version__
    if __version__ != VERSION:
        raise RuntimeError("Nonproduction candidate version differs")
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
        raise RuntimeError("Exact separately approved product allocation required")
    fixed = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": signing.REPOSITORY,
             "GITHUB_EVENT_NAME": "push", "GITHUB_REF": REF, "GITHUB_ACTOR": "justintanghx",
             "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_RUN_ATTEMPT": "1",
             "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted"}
    if any(context.get(key) != item for key, item in fixed.items()):
        raise RuntimeError("Single owner-created hosted Windows attempt required")
    if sys.platform != "win32" or not signing._hex(context.get("GITHUB_SHA"), 40):
        raise RuntimeError("Native immutable workflow required")
    event = signing._json(Path(context["GITHUB_EVENT_PATH"]),
                          signing._sha256(Path(context["GITHUB_EVENT_PATH"])))
    if (event.get("created") is not True or event.get("deleted") is not False
            or event.get("forced") is not False or event.get("before") != "0" * 40
            or event.get("after") != context["GITHUB_SHA"]
            or event.get("ref") != REF):
        raise RuntimeError("Fresh activation ref only; recreation and retries forbidden")


def make_transport(destination: Path, payload: Path, source: Path,
                   metadata: dict[str, bytes], rows: list[dict]) -> dict:
    """Write one measured ZIP and reopen every byte before upload eligibility."""
    if source.stat().st_size > LIMITS["source_archive_bytes"]:
        raise RuntimeError("Source archive cap exceeded")
    if sum(row["bytes"] for row in rows) > LIMITS["payload_bytes"]:
        raise RuntimeError("Unsigned payload cap exceeded")
    if signing.inventory_rows(payload) != rows:
        raise RuntimeError("Payload changed before transport")
    expected = {"payload/" + row["path"]: row for row in rows}
    expected["source.zip"] = {"bytes": source.stat().st_size, "sha256": signing._sha256(source)}
    for name, raw in metadata.items():
        if name not in {"experiment.json", "policy.json", "evidence/identity.json",
                        "evidence/unsigned-build.json", "evidence/self-test.txt"}:
            raise RuntimeError("Transport metadata allowlist differs")
        if len(raw) > signing.MAX_JSON:
            raise RuntimeError("Transport metadata cap exceeded")
        expected[name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    with destination.open("xb") as output, zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.write(source, "source.zip")
        for row in rows:
            archive.write(payload / row["path"], "payload/" + row["path"])
            if output.tell() > LIMITS["transport_bytes"]:
                raise RuntimeError("Unsigned transport cap exceeded; upload refused")
        for name, raw in metadata.items():
            archive.writestr(name, raw)
    if destination.stat().st_size > LIMITS["transport_bytes"]:
        raise RuntimeError("Unsigned transport cap exceeded; upload refused")
    package_content_digest(destination)
    with zipfile.ZipFile(destination) as archive:
        if {info.filename for info in archive.infolist()} != set(expected):
            raise RuntimeError("Transport coverage differs")
        for info in archive.infolist():
            row = expected[info.filename]
            with archive.open(info) as member:
                actual = hashlib.file_digest(member, "sha256").hexdigest()
            if info.file_size != row["bytes"] or actual != row["sha256"]:
                raise RuntimeError("Transport member differs")
    if signing.inventory_rows(payload) != rows or signing._sha256(source) != expected["source.zip"]["sha256"]:
        raise RuntimeError("Source or payload changed during transport")
    return {"bytes": destination.stat().st_size, "sha256": signing._sha256(destination),
            "files": len(expected), "all_members_reopened": True}


def package_product(value: dict, build: Path, output: Path) -> dict:
    """Reuse the actual cloud_dev builder and qualified locked-vpk readbacks."""
    verify_packet(value, os.environ)
    build = Path(build).resolve()
    cloud_dev.unsigned_evidence(build, str(output / "build-evidence"),
                               **{"commit": value["source"]["commit"], "tree": value["source"]["tree"],
                                  "attempt": "1", "build_status": "success"})
    payload = build / "dist/CostFlow"
    rows = signing.inventory_rows(payload)
    if sum(row["bytes"] for row in rows) > LIMITS["payload_bytes"]:
        raise RuntimeError("Unsigned payload cap exceeded")
    if (payload / "_internal/_baked_version.txt").read_text().strip() != VERSION:
        raise RuntimeError("Actual baked candidate version differs")
    lock = json.loads((ROOT / mechanics.LOCK_NAME).read_text())
    mechanics.validate_lock(lock)
    archive = output / "vpk.nupkg"
    mechanics.download_tool(archive, lock)
    tool = mechanics.extract_locked_tool(archive, output / "tool", lock)
    dotnet = shutil.which("dotnet.exe")
    if dotnet is None:
        raise RuntimeError("Preinstalled .NET 8 required; no runtime installation")
    logs = output / "logs"
    logs.mkdir()
    env = mechanics.child_environment(os.environ)
    host = mechanics.host_identity(Path(dotnet).resolve())
    runtimes = mechanics.command([dotnet, "--list-runtimes"], output, env, logs, "runtimes")
    if not any(line.startswith("Microsoft.NETCore.App 8.0.") for line in runtimes.splitlines()):
        raise RuntimeError("Preinstalled .NET 8 required; no runtime installation")
    release = output / "packages"
    release.mkdir()
    diagnostics = {}
    mechanics.command([dotnet, str(tool), "pack", "--packId", "CostFlow",
        "--packVersion", VERSION, "--packDir", str(payload), "--mainExe", "CostFlow.exe",
        "--runtime", "win-x64", "--outputDir", str(release), "--packTitle", "CostFlow",
        "--packAuthors", "CostFlow Internal", "--skipVeloAppCheck", "--noDefaultExclude"],
        output, env, logs, "pack", diagnostics, timeout_seconds=LIMITS["pack_timeout_seconds"])
    packages = signing.inventory_rows(release)
    if sum(row["bytes"] for row in packages) > LIMITS["package_total_bytes"]:
        raise RuntimeError("Ephemeral package cap exceeded")
    if signing.inventory_rows(payload) != rows:
        raise RuntimeError("Pack mutated unsigned inputs")
    readback = mechanics.validate_fixture_assets(payload, release / f"CostFlow-{VERSION}-full.nupkg",
        release / "CostFlow-win-Portable.zip", release / "CostFlow-win-Setup.exe", VERSION,
        lock["members"]["vendor/update.exe"]["sha256"], diagnostics,
        package_id="CostFlow", main_exe="CostFlow.exe")
    feed_path = release / "releases.win.json"
    signing._ordinary(feed_path)
    if feed_path.stat().st_size > signing.MAX_JSON:
        raise RuntimeError("Candidate feed cap exceeded")
    feed_value = signing._json(feed_path, signing._sha256(feed_path))
    assets = feed_value.get("Assets")
    if not isinstance(assets, list) or len(assets) != 1:
        raise RuntimeError("Fresh candidate feed must contain one full package only")
    row = feed._validate_asset(assets[0], label="candidate", candidate_prerelease=True)
    full = release / f"CostFlow-{VERSION}-full.nupkg"
    if row["Version"] != VERSION or row["Type"] != "Full":
        raise RuntimeError("Candidate feed identity differs")
    feed._require_matching_row([row], version=VERSION, package_type="Full", local=feed._local_identity(full))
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
        "feed_sha256": signing._sha256(feed_path),
        "limits": LIMITS, **FALSE_FLAGS}
    # This experiment lacks retained acceptance reports. It cannot be relabelled
    # as the stricter existing signing intake by borrowing unrelated receipts.
    public = output / "public"
    public.mkdir()
    metadata = {"experiment.json": (json.dumps(result, indent=2) + "\n").encode(),
                "policy.json": (json.dumps(policy, indent=2) + "\n").encode()}
    metadata.update({"evidence/" + name: (build / name).read_bytes()
                     for name in ("identity.json", "unsigned-build.json", "self-test.txt")})
    result["transport"] = make_transport(public / "unsigned-product.zip", payload, source, metadata, rows)
    if signing.inventory_rows(release) != packages or signing._sha256(archive) != lock["package"]["sha256"]:
        raise RuntimeError("Tool or packages changed during final readback")
    verify_packet(value, os.environ)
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
    try:
        result = package_product(value, args.build, output)
    except Exception as error:
        # Full exceptions can carry paths/tool text. Fixed categories only.
        result = {"schema": "costflow.unsigned_product_result.v1", "passed": False,
                  "failure_code": mechanics.failure_code(error), **FALSE_FLAGS}
        if not (output / "public").exists():
            (output / "public").mkdir()
        (output / "failure.json").write_text(json.dumps(result) + "\n")
        print(json.dumps(result))
        return 1
    print(json.dumps({"schema": result["schema"], "passed": True, "transport": result["transport"], **FALSE_FLAGS}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({"schema": "costflow.unsigned_product_result.v1", "passed": False,
                          "failure_code": mechanics.failure_code(error), **FALSE_FLAGS}))
        raise SystemExit(1) from None

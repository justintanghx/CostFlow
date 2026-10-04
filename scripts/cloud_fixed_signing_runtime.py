"""Fixed standing-route adapter around the preserved internal native signer.

Metadata is acquired by the fixed workflow/Root guard, never by this verifier.
Candidate archives are read as data. Only hash-pinned trusted intake code is
imported. No credentials, network, store, key or application execution here.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import cloud_fixed_signing as fixed  # noqa: E402
from scripts import cloud_signing_trust as trust  # noqa: E402
from scripts.fixed_signing_runtime import cloud_signing_diagnostics as diagnostics  # noqa: E402
from scripts.fixed_signing_runtime import (  # noqa: E402
    intake_contract,
    source_contract,
)
from scripts.fixed_signing_runtime import release_signing_preflight as gate  # noqa: E402

RUNTIME = ROOT / "scripts/fixed_signing_runtime"
INPUT_POLICY_SHA = "1565367b851c7aa7e2f889d8b31643d3dad70eada6ddc178ae4efd5cd4549d75"
FALSE = {
    k: False
    for k in (
        "product_acceptance_qualified",
        "release_qualified",
        "signing_qualified",
        "timestamp_qualified",
        "cleanup_qualified",
        "promotion_allowed",
        "key_operations_performed",
        "input_application_executed",
        "trust_store_changed",
    )
}
READBACK = "costflow.internal_test_signing_readback.v1"
RESULT = "costflow.internal_test_signing_result.v1"
require = fixed.require
UPLOAD_BYTES = 240 * 1024 * 1024
# The Actions ZIP wrapper (level 0) and the later duplicate/failure diagnostic
# still count against the same approved aggregate upload/download budget.
WRAPPER_RESERVE = 1024 * 1024
DIAGNOSTIC_RESERVE = 131072
RESULT_ARCHIVE_CAP = UPLOAD_BYTES - WRAPPER_RESERVE - DIAGNOSTIC_RESERVE
DISK_RESERVE = 64 * 1024 * 1024
RESULT_ARCHIVE = "costflow-fixed-result.zip"
RESULT_RECEIPTS = {
    "request.json": "costflow-fixed-api/request.json",
    "authority.json": "costflow-fixed-api/authority.json",
    "context.json": "costflow-fixed-api/context.json",
    "request-policy.json": "costflow-fixed-api/request-policy.json",
    "approval.json": "costflow-fixed-api/approval.json",
    "unsigned-manifest.json": "costflow-prepared-input/internal-input.json",
    "normalized-input.json": "costflow-prepared-input/normalized-input.json",
    "readback.json": "costflow-prepared-signing/readback.json",
    "result.json": "costflow-prepared-signing/result.json",
    "root-result.json": "costflow-root-result.json",
    "supervisor.json": "costflow-root-diagnostics/supervisor.json",
    "private-diagnostic.json": "costflow-prepared-signing/diagnostic.json",
    "synthetic-profile.json": "costflow-fixed-synthetic-profile.json",
}


def load(path: Path, sha: str | None = None) -> dict:
    return gate._json(path, sha or gate._sha256(path))


def write_new(path: Path, value: dict) -> str:
    with path.open("xb") as stream:
        stream.write(fixed.encoded(value))
    return gate._sha256(path)


def git_identity(path: Path) -> dict:
    def run(*args):
        return (
            subprocess.check_output(
                ["git", "--no-pager", "-c", "core.fsmonitor=false", "-C", str(path), *args],
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )

    require(not run("status", "--porcelain", "--untracked-files=all"), "FIXED_CODE_DIRTY")
    return {"commit": run("rev-parse", "HEAD"), "tree": run("rev-parse", "HEAD^{tree}")}


def qualified_intake(path: Path):
    require(git_identity(path) == fixed.INTAKE, "FIXED_INTAKE_CODE")
    source = path / "scripts/cloud_signing_input_inspection.py"
    require(
        gate._sha256(source) == "5b7e4ce002d54bdad4615476dfa62b39ce5fdeb99382b5211f90bdb08afd5547",
        "FIXED_INTAKE_MODULE",
    )
    return intake_contract


def check_core_readiness(readiness: dict, helper_sha: str) -> None:
    """An owner approval cannot turn the current opaque failed core into a pass.

    The tracked record binds C's diagnostic code and reports its native snapshot.
    The first acceptance requests use explicit bounded rehearsal authorization;
    standing use separately requires acceptance of this exact entry implementation.
    """
    require(
        set(readiness)
        == {
            "schema",
            "status",
            "signer",
            "helper_sha256",
            "diagnostic_fix_source",
            "safe_private_diagnostics_integrated",
            "private_validation_native_passed",
            "signing_readback_native_passed",
            "owned_cleanup_native_passed",
            "native_receipt_sha256",
        }
        and readiness["schema"] == "costflow.fixed_signing_core_readiness.v1"
        and readiness["status"] in {"native-pending", "passed"}
        and gate._same(readiness["signer"], fixed.CODE)
        and gate._same(readiness["diagnostic_fix_source"], fixed.CODE)
        and readiness["helper_sha256"] == helper_sha
        and gate._hex(helper_sha)
        and readiness["safe_private_diagnostics_integrated"] is True
        and all(
            type(readiness[name]) is bool
            for name in (
                "private_validation_native_passed",
                "signing_readback_native_passed",
                "owned_cleanup_native_passed",
            )
        ),
        "FIXED_CORE_NATIVE_DIAGNOSTICS_PENDING",
    )
    passed = all(
        readiness[name] is True
        for name in (
            "private_validation_native_passed",
            "signing_readback_native_passed",
            "owned_cleanup_native_passed",
        )
    )
    require(
        (
            readiness["status"] == "passed"
            and passed
            and gate._hex(readiness["native_receipt_sha256"])
        )
        or (
            readiness["status"] == "native-pending"
            and readiness["native_receipt_sha256"] == ""
            and all(
                readiness[name] is False
                for name in (
                    "private_validation_native_passed",
                    "signing_readback_native_passed",
                    "owned_cleanup_native_passed",
                )
            )
        ),
        "FIXED_CORE_NATIVE_SNAPSHOT",
    )


def check_authority(policy: dict, authority: dict, context: dict, policy_sha: str) -> None:
    fixed.check_policy(policy)
    require(policy["execution_enabled"] is True, "FIXED_EXECUTION_DISABLED")
    check_core_readiness(
        load(ROOT / "scripts/cloud_fixed_signing_core_readiness.json"),
        gate._sha256(RUNTIME / "Invoke-PreparedSigning.ps1"),
    )
    require(
        set(authority)
        == {
            "schema",
            "enabled",
            "policy_sha256",
            "workflow_sha",
            "implementation",
            "native_rehearsal_authorization_sha256",
            "approval_template",
            "execution_scope",
            "authorization_batch",
        }
        and authority["schema"] == "costflow.fixed_signing_authority.v1"
        and authority["enabled"] is True
        and authority["policy_sha256"] == policy_sha
        and gate._hex(policy_sha)
        and gate._hex(authority["workflow_sha"], 40)
        and context["workflow_sha"] == authority["workflow_sha"]
        and context["implementation"] == authority["implementation"]
        and gate._hex(authority["native_rehearsal_authorization_sha256"])
        and gate._hex(authority["authorization_batch"])
        and authority["authorization_batch"]
        == os.environ.get("APPROVED_FIXED_AUTHORIZATION_BATCH"),
        "FIXED_STANDING_AUTHORITY",
    )
    template = authority["approval_template"]
    input_policy = load(RUNTIME / "cloud_signing_policy.json", INPUT_POLICY_SHA)
    require(
        set(template)
        == {
            "schema",
            "repository",
            "source",
            "policy_sha256",
            "custody",
            "signing",
            "confirmation",
            "qualification",
            "promotion_allowed",
            "limits",
        }
        and template["schema"] == "costflow.internal_test_signing_approval.v1"
        and template["repository"] == fixed.DESTINATION
        and template["source"] == input_policy["source"]
        and template["policy_sha256"] == INPUT_POLICY_SHA
        and gate._same(template["qualification"], FALSE)
        and template["promotion_allowed"] is False
        and gate._same(
            template["limits"],
            {
                "job_minutes": 30,
                "max_weighted_minutes": 60,
                "max_jobs": 1,
                "max_attempts": 1,
                "transport_bytes": 249561088,
                "upload_bytes": 251658240,
                "retention_days": 1,
                "max_incremental_usd": 0,
                "application_execution_allowed": False,
                "installer_execution_allowed": False,
                "machine_trust_allowed": False,
            },
        )
        and template["custody"]["pfx_sha256"]
        == "1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69"
        and type(template["custody"]["pfx_bytes"]) is int
        and template["custody"]["pfx_bytes"] == 4540
        and template["confirmation"]["approved"] is True
        and template["signing"]["trust"]["mode"] == trust.INTERNAL_MODE,
        "FIXED_NATIVE_SCOPE",
    )
    approval = {**template, "implementation": authority["implementation"]}
    gate.verify_owner_authority(
        input_policy, approval, context, expected_ref="refs/tags/" + fixed.REF
    )


def check_request_scope(authority: dict, request: dict) -> None:
    """A first rehearsal is bounded authorization, never a claimed acceptance."""
    fixed.check_request(request)
    scope = authority["execution_scope"]
    require(
        isinstance(scope, dict)
        and set(scope)
        == {"mode", "artifacts", "accepted_receipt_sha256", "accepted_implementation"},
        "FIXED_EXECUTION_SCOPE",
    )
    require(
        isinstance(scope["artifacts"], list)
        and all(
            isinstance(value, str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", value)
            and int(value) <= 2**63 - 1
            for value in scope["artifacts"]
        ),
        "FIXED_EXECUTION_SCOPE",
    )
    if scope["mode"] == "acceptance-only":
        require(
            len(scope["artifacts"]) == 1
            and scope["accepted_receipt_sha256"] == ""
            and gate._same(scope["accepted_implementation"], {"commit": "", "tree": ""})
            and request["artifact_id"] in scope["artifacts"],
            "FIXED_ACCEPTANCE_REQUEST_SCOPE",
        )
    else:
        require(
            scope["mode"] == "standing"
            and scope["artifacts"] == []
            and gate._hex(scope["accepted_receipt_sha256"])
            and gate._same(scope["accepted_implementation"], authority["implementation"]),
            "FIXED_STANDING_ACCEPTANCE_REQUIRED",
        )


def verify_current_history(
    request: dict, history: dict, run_id: str, context: dict, authority: dict
) -> None:
    fixed.verify_history(request, history, run_id, authority["authorization_batch"])
    current = next(row for row in history["workflow_runs"] if row["id"] == int(run_id))
    require(
        current.get("event") == "workflow_dispatch"
        and current.get("path") == ".github/workflows/" + fixed.WORKFLOW
        and current.get("head_branch") == fixed.REF
        and current.get("head_sha") == context["workflow_sha"]
        and current["repository"]["full_name"]
        == current["head_repository"]["full_name"]
        == fixed.DESTINATION
        and current["actor"]["login"] == current["triggering_actor"]["login"] == "justintanghx",
        "FIXED_CURRENT_RUN_IDENTITY",
    )


def normalized_inventory(request: dict, source: dict, transport: Path) -> dict:
    # Validate counts and sizes before CRC/hash reads. The shared gate checks
    # Windows paths, types, aliases and collisions before any extraction.
    with zipfile.ZipFile(transport) as archive:
        members = archive.infolist()
        require(
            0 < len(members) <= fixed.LIMITS["max_files"]
            and all(not row.is_dir() for row in members)
            and sum(row.file_size for row in members) <= fixed.LIMITS["unpacked_bytes"],
            "FIXED_TRANSPORT_CAP",
        )
        fixed.package_content_digest(transport)
        files, metadata = [], []
        for info in sorted(members, key=lambda row: row.filename):
            with archive.open(info) as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            payload = info.filename.startswith("payload/")
            row = {
                "path": info.filename.removeprefix("payload/") if payload else info.filename,
                "bytes": info.file_size,
                "sha256": digest,
            }
            (files if payload else metadata).append(row)
    manifest = {
        "schema": "costflow.fixed_signing_inventory.v1",
        "source": {k: source[k] for k in ("commit", "tree")},
        "files": files,
        "sign_targets": ["CostFlow.exe"],
        "transport_metadata": metadata,
    }
    require(
        hashlib.sha256(fixed.encoded(manifest)).hexdigest() == request["manifest_sha256"]
        and hashlib.sha256(fixed.encoded(files)).hexdigest() == request["inventory_sha256"],
        "FIXED_REQUEST_BYTES",
    )
    return manifest


class BoundedArchiveWriter:
    """Bound physical ZIP bytes, including rewritten headers/central directory."""

    def __init__(self, stream, cap):
        self.stream, self.cap = stream, cap

    def write(self, data):
        require(self.stream.tell() + len(data) <= self.cap, "FIXED_RESULT_UPLOAD_CAP")
        return self.stream.write(data)

    def tell(self):
        return self.stream.tell()

    def seek(self, *args):
        return self.stream.seek(*args)

    def flush(self):
        self.stream.flush()


def pack_result(runner_temp: Path) -> dict:
    """One bounded compressed archive directly from already verified payload.

    No raw staging copy. Receipts are closed-listed and every payload byte is
    re-bound to readback while compressed. Only this newly created output is
    removed on failure; pre-existing files and the signing output are preserved.
    """
    require(runner_temp.is_dir()
            and not any(p.is_symlink() or p.is_junction() for p in (runner_temp, *runner_temp.parents)),
            "FIXED_RESULT_DIRECTORY")
    output = runner_temp / RESULT_ARCHIVE
    require(not output.exists() and not output.is_symlink(), "FIXED_RESULT_EXISTS")
    receipts = {}
    for name, relative in RESULT_RECEIPTS.items():
        path = runner_temp / relative
        gate._ordinary(path)
        require(0 < path.stat().st_size <= 4 * 1024 * 1024, "FIXED_RESULT_RECEIPT_CAP")
        receipts[name] = {"path": path, "bytes": path.stat().st_size, "sha256": gate._sha256(path)}
    readback = load(receipts["readback.json"]["path"], receipts["readback.json"]["sha256"])
    require(readback.get("schema") == READBACK, "FIXED_RESULT_READBACK")
    rows = gate._declared_inventory(readback["files"])
    root = runner_temp / "costflow-prepared-signing/payload"
    gate._inventory(readback["files"], root)
    members = {"payload/" + name: {**row, "path": root / name} for name, row in rows.items()}
    members.update(receipts)
    unpacked = sum(row["bytes"] for row in members.values())
    require(len(members) <= fixed.LIMITS["max_files"] + len(RESULT_RECEIPTS)
            and unpacked <= fixed.LIMITS["unpacked_bytes"], "FIXED_RESULT_UNPACKED_CAP")
    require(shutil.disk_usage(runner_temp).free >= RESULT_ARCHIVE_CAP + DISK_RESERVE,
            "FIXED_RESULT_DISK_CAP")
    created = False
    try:
        with output.open("xb") as stream:
            created = True
            writer = BoundedArchiveWriter(stream, RESULT_ARCHIVE_CAP)
            with zipfile.ZipFile(writer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for name, row in sorted(members.items()):
                    gate._ordinary(row["path"], public_ca_bundle=name == "payload/_internal/certifi/cacert.pem")
                    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o100644 << 16
                    info.file_size = row["bytes"]
                    digest, size = hashlib.sha256(), 0
                    with row["path"].open("rb") as source, archive.open(info, "w") as member:
                        while chunk := source.read(1024 * 1024):
                            size += len(chunk)
                            require(size <= row["bytes"], "FIXED_RESULT_SOURCE_CHANGED")
                            digest.update(chunk)
                            member.write(chunk)
                    require(size == row["bytes"] and digest.hexdigest() == row["sha256"],
                            "FIXED_RESULT_SOURCE_CHANGED")
        size = output.stat().st_size
        require(0 < size <= RESULT_ARCHIVE_CAP, "FIXED_RESULT_UPLOAD_CAP")
        return {"schema": "costflow.fixed_signing_result_archive.v1", "archive": RESULT_ARCHIVE,
                "bytes": size, "sha256": gate._sha256(output), "unpacked_bytes": unpacked,
                "member_count": len(members), "upload_bytes_limit": UPLOAD_BYTES,
                "wrapper_reserve_bytes": WRAPPER_RESERVE,
                "diagnostic_reserve_bytes": DIAGNOSTIC_RESERVE, "retention_days": 1,
                "promotion_allowed": False}
    except BaseException:
        if created:
            output.unlink()
        raise


def reconstruct(
    request: dict,
    policy: dict,
    run: dict,
    artifact: dict,
    outer: Path,
    scratch: Path,
    inspection,
    proof: dict,
    authority: dict,
) -> dict:
    fixed.check_request(request)
    fixed.check_policy(policy)
    fixed.verify_producer(request, policy, run, artifact, authority)
    input_policy = derived_profile(request, policy, run, proof, authority)
    gate._ordinary(outer)
    require(
        0 < outer.stat().st_size <= fixed.LIMITS["transport_bytes"]
        and outer.stat().st_size == artifact["size_in_bytes"]
        and gate._sha256(outer) == request["artifact_sha256"],
        "FIXED_OUTER_BYTES",
    )
    require(
        not scratch.exists()
        and not any(p.is_symlink() or p.is_junction() for p in scratch.parents),
        "FIXED_FRESH_INPUT",
    )
    with zipfile.ZipFile(outer) as archive:
        require(
            len(archive.infolist()) == 1
            and archive.infolist()[0].filename == "unsigned-product.zip"
            and 0 < archive.infolist()[0].file_size <= fixed.LIMITS["transport_bytes"],
            "FIXED_OUTER_MEMBER",
        )
        fixed.package_content_digest(outer)
        scratch.mkdir()
        transport = scratch / "unsigned-product.zip"
        with archive.open("unsigned-product.zip") as source, transport.open("xb") as dest:
            while chunk := source.read(1024 * 1024):
                dest.write(chunk)
    normalized = normalized_inventory(request, input_policy["source"], transport)
    path = scratch / "normalized-input.json"
    write_new(path, normalized)
    fixed.verify_bytes(request, policy, artifact, path, outer, transport)
    require(
        normalized["source"] == {k: input_policy["source"][k] for k in ("commit", "tree")},
        "FIXED_SOURCE_POLICY",
    )
    with zipfile.ZipFile(transport) as archive:
        inspection.unsigned_pe(archive)  # exact qualified parser; never execute a candidate.
        for info in archive.infolist():
            destination = scratch / info.filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("xb") as dest:
                while chunk := source.read(1024 * 1024):
                    dest.write(chunk)
    gate.verify_source_archive(input_policy, scratch / "source.zip")
    gate._inventory(normalized["files"], scratch / "payload")
    # Validate the original producer's identity, unsigned main and self-test as
    # data, without executing its scripts or relying on its asserted authority.
    identity = load(scratch / "evidence/identity.json")
    build = load(scratch / "evidence/unsigned-build.json")
    self_test = (scratch / "evidence/self-test.txt").read_bytes()
    main = next(row for row in normalized["files"] if row["path"] == "CostFlow.exe")
    require(
        identity["head"] == input_policy["source"]["commit"]
        and identity["tree"] == input_policy["source"]["tree"]
        and identity["dirty"] is False
        and identity["command"] == "build-unsigned"
        and identity["python"] == "3.13.7"
        and build["schema"] == "costflow.unsigned_build.v1"
        and build["source"] == normalized["source"]
        and build["release_qualified"] is False
        and build["executable"]
        == {"name": "CostFlow.exe", "bytes": main["bytes"], "sha256": main["sha256"]}
        and build["self_test_sha256"] == hashlib.sha256(self_test).hexdigest()
        and self_test.splitlines()
        and self_test.splitlines()[-1] == b"SELFTEST_OK"
        and b"SELFTEST_FAILED" not in self_test,
        "FIXED_ORIGINAL_EVIDENCE",
    )
    source = next(row for row in normalized["transport_metadata"] if row["path"] == "source.zip")
    manifest = {
        "schema": "costflow.internal_test_signing_input.v1",
        "scope": "fixed-artifact-request-v1",
        "source": input_policy["source"],
        "recipe_sha256": input_policy["recipe_sha256"],
        "producer": {
            "run_id": run["id"],
            "workflow_commit": run["head_sha"],
            "workflow_path": run["path"],
            "branch": run["head_branch"],
        },
        "artifact": {
            "id": artifact["id"],
            "name": artifact["name"],
            "bytes": artifact["size_in_bytes"],
            "sha256": request["artifact_sha256"],
        },
        "source_archive": {k: source[k] for k in ("bytes", "sha256")},
        "files": normalized["files"],
        "sign_targets": ["CostFlow.exe"],
        "original_evidence": [
            r for r in normalized["transport_metadata"] if r["path"] != "source.zip"
        ],
        "qualification": FALSE,
        "request": request,
    }
    write_new(scratch / "internal-input.json", manifest)
    return manifest


def verify_input(policy: dict, manifest: dict, payload: Path, source: Path, request: dict) -> dict:
    gate.check_policy(policy)
    require(
        set(manifest)
        == {
            "schema",
            "scope",
            "source",
            "recipe_sha256",
            "producer",
            "artifact",
            "source_archive",
            "files",
            "sign_targets",
            "original_evidence",
            "qualification",
            "request",
        }
        and manifest["schema"] == "costflow.internal_test_signing_input.v1"
        and manifest["scope"] == "fixed-artifact-request-v1"
        and manifest["source"] == policy["source"]
        and manifest["source"]["commit"] == request["source_commit"]
        and manifest["recipe_sha256"] == policy["recipe_sha256"]
        and manifest["request"] == fixed.check_request(request)
        and gate._same(manifest["qualification"], FALSE)
        and manifest["sign_targets"] == ["CostFlow.exe"]
        and hashlib.sha256(fixed.encoded(manifest["files"])).hexdigest()
        == request["inventory_sha256"],
        "FIXED_NATIVE_INPUT",
    )
    rows = gate._declared_inventory(manifest["files"])
    require(
        [p for p in rows if Path(p).name.casefold() == "costflow.exe"] == ["CostFlow.exe"],
        "FIXED_UNIQUE_COSTFLOW_TARGET",
    )
    gate._inventory(manifest["files"], payload)
    gate._ordinary(source)
    require(
        source.stat().st_size == manifest["source_archive"]["bytes"]
        and gate._sha256(source) == manifest["source_archive"]["sha256"],
        "FIXED_SOURCE_BYTES",
    )
    gate.verify_source_archive(policy, source)
    return {"internal_input_consistent": True, **gate._disabled()}


def derived_profile(request: dict, policy: dict, run: dict, proof: dict, authority: dict) -> dict:
    return source_contract.derive_profile(
        load(RUNTIME / "cloud_signing_policy.json", INPUT_POLICY_SHA),
        request,
        policy,
        run,
        proof,
        authority,
    )


def profile_for_manifest(manifest: dict) -> dict:
    profile = load(RUNTIME / "cloud_signing_policy.json", INPUT_POLICY_SHA)
    profile["source"] = copy.deepcopy(manifest["source"])
    profile["recipe_sha256"] = copy.deepcopy(manifest["recipe_sha256"])
    return profile


def approval_for(
    authority: dict,
    request: dict,
    manifest: dict,
    manifest_sha: str,
    run_id: str,
    authority_sha: str,
) -> dict:
    return {
        **copy.deepcopy(authority["approval_template"]),
        "enabled": True,
        "source": copy.deepcopy(manifest["source"]),
        "policy_sha256": hashlib.sha256(fixed.encoded(profile_for_manifest(manifest))).hexdigest(),
        "implementation": authority["implementation"],
        "internal_manifest_sha256": manifest_sha,
        "payload_inventory_sha256": request["inventory_sha256"],
        "fixed_request": {
            "inputs": request,
            "fingerprint": hashlib.sha256(fixed.encoded(request)).hexdigest(),
            "signing_run_id": run_id,
            "authority_sha256": authority_sha,
            "authorization_batch": authority["authorization_batch"],
            "native_rehearsal_authorization_sha256": authority[
                "native_rehearsal_authorization_sha256"
            ],
        },
    }


def verify_approval(
    input_policy: dict,
    manifest: dict,
    approval: dict,
    root: Path,
    context: dict,
    run: dict,
    artifact: dict,
    policy: dict,
    authority: dict,
    request: dict,
    history: dict,
    run_id: str,
    policy_sha: str,
    authority_sha: str,
    proof: dict,
) -> dict:
    check_authority(policy, authority, context, policy_sha)
    check_request_scope(authority, request)
    require(
        gate._same(input_policy, derived_profile(request, policy, run, proof, authority)),
        "FIXED_DERIVED_SOURCE_POLICY",
    )
    require(
        gate._same(
            approval,
            approval_for(
                authority,
                request,
                manifest,
                gate._sha256(root / "internal-input.json"),
                run_id,
                authority_sha,
            ),
        ),
        "FIXED_DERIVED_APPROVAL",
    )
    fixed.verify_producer(request, policy, run, artifact, authority)
    verify_current_history(request, history, run_id, context, authority)
    verify_input(input_policy, manifest, root / "payload", root / "source.zip", request)
    normalized = load(root / "normalized-input.json", request["manifest_sha256"])
    require(manifest["files"] == normalized["files"], "FIXED_NORMALIZED_INVENTORY")
    require(
        manifest["producer"]
        == {
            "run_id": run["id"],
            "workflow_commit": run["head_sha"],
            "workflow_path": run["path"],
            "branch": run["head_branch"],
        }
        and manifest["artifact"]
        == {
            "id": artifact["id"],
            "name": artifact["name"],
            "bytes": artifact["size_in_bytes"],
            "sha256": request["artifact_sha256"],
        }
        and manifest["original_evidence"]
        == [r for r in normalized["transport_metadata"] if r["path"] != "source.zip"],
        "FIXED_NATIVE_PROVENANCE",
    )
    for row in normalized["transport_metadata"]:
        path = root / row["path"]
        gate._ordinary(path)
        require(
            path.stat().st_size == row["bytes"] and gate._sha256(path) == row["sha256"],
            "FIXED_EVIDENCE_BYTES",
        )
    sdk = load(root.parent / "costflow-signing-api/sdk.json")
    require(
        sdk["passed"] is True
        and sdk["cleanup_diagnostic"] is None
        and sdk["tool"]["path"] == approval["signing"]["signtool_path"]
        and sdk["tool"]["sha256_before"] == approval["signing"]["signtool_sha256"],
        "FIXED_ACTUAL_SDK",
    )
    qualified_intake(ROOT.parent / "intake-code").verify_sdk(sdk["tool"])
    return {"fixed_approval_consistent": True, **gate._disabled()}


def verify_readback(policy, receipt, root, unsigned, unsigned_sha):
    rows = gate._declared_inventory(unsigned["files"])
    require(
        receipt.get("schema") == READBACK
        and unsigned["scope"] == "fixed-artifact-request-v1"
        and unsigned["sign_targets"] == ["CostFlow.exe"],
        "FIXED_READBACK_SCOPE",
    )
    return gate._verify_readback_records(
        policy, receipt, root, unsigned, unsigned_sha, rows, internal_schema=READBACK
    )


def publication(policy, receipt, root, unsigned, unsigned_sha, result, approval_sha, readback_sha):
    diagnostic_path = root.parent / "diagnostic.json"
    gate._ordinary(diagnostic_path)
    require(0 < diagnostic_path.stat().st_size <= 8192, "FIXED_DIAGNOSTIC_CAP")
    private = diagnostics.private_diagnostic(load(diagnostic_path))
    require(
        private
        == {"primary_failure": None, "cleanup_errors": [], "cleanup_errors_truncated": False},
        "FIXED_PRIVATE_DIAGNOSTIC_NOT_CLEAN",
    )
    verify_readback(policy, receipt, root, unsigned, unsigned_sha)
    return gate._verify_publication_result(
        policy, unsigned, unsigned_sha, result, approval_sha, readback_sha, result_schema=RESULT
    )


def environment_context() -> dict:
    require(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_OS") == "Windows"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("GITHUB_JOB") == "sign",
        "FIXED_HOSTED_CONTEXT",
    )
    return {
        "repository": os.environ["GITHUB_REPOSITORY"],
        "event": os.environ["GITHUB_EVENT_NAME"],
        "actor": os.environ["GITHUB_ACTOR"],
        "triggering_actor": os.environ["GITHUB_TRIGGERING_ACTOR"],
        "attempt": int(os.environ["GITHUB_RUN_ATTEMPT"]),
        "workflow_sha": os.environ["GITHUB_WORKFLOW_SHA"],
        "approved_workflow_sha": os.environ["APPROVED_WORKFLOW_SHA"],
        "ref": os.environ["GITHUB_REF"],
        "implementation": git_identity(ROOT),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=[
            "authority",
            "prepare",
            "input",
            "approval",
            "history",
            "readback",
            "publication",
            "pack-result",
            "cms",
        ],
    )
    for name in (
        "policy",
        "manifest",
        "artifact-root",
        "source-archive",
        "unsigned-manifest",
        "approval",
        "context",
        "run",
        "artifact",
        "result",
        "history",
        "outer",
        "runner-temp",
    ):
        parser.add_argument("--" + name, type=Path)
    for name in ("policy-sha256", "manifest-sha256", "unsigned-manifest-sha256", "approval-sha256"):
        parser.add_argument("--" + name)
    args = parser.parse_args(argv)
    try:
        if args.mode == "pack-result":
            result = pack_result(args.runner_temp)
            print(json.dumps(result, allow_nan=False))
            return 0
        if args.mode == "cms":
            return gate.main(["cms", "--artifact-root", str(args.artifact_root)])
        api = Path(os.environ["RUNNER_TEMP"]) / "costflow-fixed-api"
        request = load(api / "request.json")
        policy_path = ROOT / "scripts/cloud_fixed_signing_policy.json"
        authority_path = api / "authority.json"
        policy, authority = load(policy_path), load(authority_path)
        policy_sha, authority_sha = gate._sha256(policy_path), gate._sha256(authority_path)
        require(
            authority_sha == os.environ["APPROVED_FIXED_AUTHORITY_SHA256"], "FIXED_AUTHORITY_HASH"
        )
        context = environment_context()
        check_authority(policy, authority, context, policy_sha)
        check_request_scope(authority, request)
        run_id = os.environ["GITHUB_RUN_ID"]
        if args.mode == "authority":
            result = {"fixed_request_authority_consistent": True, **gate._disabled()}
        elif args.mode == "history":
            verify_current_history(request, load(args.history), run_id, context, authority)
            result = {"retained_history_duplicate_check_passed": True, **gate._disabled()}
        elif args.mode == "prepare":
            run, artifact = load(api / "run.json"), load(api / "artifact.json")
            verify_current_history(request, load(api / "history.json"), run_id, context, authority)
            require(git_identity(ROOT.parent / "signer-code") == fixed.CODE, "FIXED_SIGNER_SOURCE")
            inspection = qualified_intake(ROOT.parent / "intake-code")
            scratch = api.parent / "costflow-prepared-input"
            proof = load(api / "source-proof.json")
            input_policy = derived_profile(request, policy, run, proof, authority)
            request_policy_sha = write_new(api / "request-policy.json", input_policy)
            manifest = reconstruct(
                request, policy, run, artifact, args.outer, scratch, inspection, proof, authority
            )
            derived = approval_for(
                authority,
                request,
                manifest,
                gate._sha256(scratch / "internal-input.json"),
                run_id,
                authority_sha,
            )
            sha = write_new(api / "approval.json", derived)
            write_new(api / "context.json", context)
            write_new(api.parent / "costflow-signing-api/context.json", context)
            result = {
                "approval_sha256": sha,
                "unsigned_manifest_sha256": gate._sha256(scratch / "internal-input.json"),
                "policy_sha256": request_policy_sha,
                "input_consistent": True,
                **gate._disabled(),
            }
        else:
            input_policy = load(args.policy, args.policy_sha256)
            require(
                args.policy.resolve() == (api / "request-policy.json").resolve(),
                "FIXED_NATIVE_POLICY_PATH",
            )
            require(
                gate._same(
                    input_policy,
                    derived_profile(
                        request,
                        policy,
                        load(api / "run.json"),
                        load(api / "source-proof.json"),
                        authority,
                    ),
                ),
                "FIXED_DERIVED_SOURCE_POLICY",
            )
            manifest = load(args.manifest, args.manifest_sha256)
            if args.mode == "input":
                result = verify_input(
                    input_policy, manifest, args.artifact_root, args.source_archive, request
                )
            elif args.mode == "approval":
                require(load(args.context) == context, "FIXED_NATIVE_CONTEXT")
                result = verify_approval(
                    input_policy,
                    manifest,
                    load(args.approval, args.approval_sha256),
                    args.artifact_root,
                    context,
                    load(args.run),
                    load(args.artifact),
                    policy,
                    authority,
                    request,
                    load(api / "history.json"),
                    run_id,
                    policy_sha,
                    authority_sha,
                    load(api / "source-proof.json"),
                )
            else:
                unsigned = load(args.unsigned_manifest, args.unsigned_manifest_sha256)
                # Every readback is bound to the same derived approval and input;
                # signing output permits precisely the one approved EXE change.
                source_root = api.parent / "costflow-prepared-input"
                require(
                    args.unsigned_manifest.resolve()
                    == (source_root / "internal-input.json").resolve()
                    and unsigned["request"] == request,
                    "FIXED_READBACK_REQUEST",
                )
                result = verify_readback(
                    input_policy,
                    manifest,
                    args.artifact_root,
                    unsigned,
                    args.unsigned_manifest_sha256,
                )
                if args.mode == "publication":
                    verify_approval(
                        input_policy,
                        unsigned,
                        load(api / "approval.json", args.approval_sha256),
                        source_root,
                        context,
                        load(api / "publication-run.json"),
                        load(api / "publication-artifact.json"),
                        policy,
                        authority,
                        request,
                        load(api / "publication-history.json"),
                        run_id,
                        policy_sha,
                        authority_sha,
                        load(api / "publication-source-proof.json"),
                    )
                    result = publication(
                        input_policy,
                        manifest,
                        args.artifact_root,
                        unsigned,
                        args.unsigned_manifest_sha256,
                        load(args.result),
                        args.approval_sha256,
                        args.manifest_sha256,
                    )
                    approval = load(api / "approval.json", args.approval_sha256)
                    trust.check_trust_cleanup(
                        approval,
                        args.approval_sha256,
                        load(api.parent / "costflow-root-result.json"),
                    )
                    supervisor = load(api.parent / "costflow-root-diagnostics/supervisor.json")
                    require(
                        supervisor.get("wrapper_exit_code") == 0
                        and supervisor.get("cleanup_qualified") is True
                        and supervisor.get("observer_ready") is True
                        and supervisor.get("observer_stopped") is True
                        and supervisor.get("observer_exit_code") == 0
                        and supervisor.get("importer_stopped") is True
                        and supervisor.get("actual_importer_exit_code") == 0
                        and supervisor.get("release_qualified") is False,
                        "FIXED_SUPERVISOR_CLEANUP",
                    )
                    require(
                        sum(r["bytes"] for r in manifest["files"]) <= fixed.LIMITS["unpacked_bytes"],
                        "FIXED_SIGNED_UNPACKED_CAP",
                    )
        print(json.dumps(result, allow_nan=False))
        return 0
    except Exception as error:
        print(
            json.dumps(
                {
                    "input_consistent": False,
                    "signing_allowed": False,
                    "release_allowed": False,
                    "deploy_allowed": False,
                    "reason_code": fixed.rejection_code(error),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

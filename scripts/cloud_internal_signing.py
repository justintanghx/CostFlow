"""Explicit v5 internal-test intake adapter; never build, sign, import or publish."""
from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import cloud_signing_input_inspection as inspection  # noqa: E402
from scripts import cloud_signing_trust as trust  # noqa: E402
from scripts import release_signing_preflight as gate  # noqa: E402

SCHEMA = "costflow.internal_test_signing_approval.v1"
REF = "refs/heads/cloud/signing-owner-internal-v5"
MANIFEST = "internal-input.json"
READBACK = "costflow.internal_test_signing_readback.v1"
RESULT = "costflow.internal_test_signing_result.v1"
RECEIPT = "docs/signing-owner-approval/run-37176577784.receipt.json"
RECEIPT_SHA256 = "6852f940d5952db6be27a4a3dd1427725f6fc07493e429fcb1384c8d96011985"
INTAKE_SOURCE = {"commit": "d32fc2f3047186a798e19dd55917cd991d84b211",
                 "tree": "5fab76fd24a9e5c7946c7515a20f1f27735dfb8a"}
INTAKE_FILES = {
    ".github/workflows/cloud-signing-input-inspection.yml": "3c379a89acaec2a2e77d76e9e453de1906fcc7b56fef1bc5afe92b57de02ef88",
    "costflow/__init__.py": "93b7979db1cd3be54d4baa90b8329454cc40c85fd6da77c349cf73dea98331a7",
    "costflow/services/package_content.py": "c0a3659ad7f5a9c1211dca860d54a747587bfedb0467b067b975390c4d53775a",
    "scripts/Measure-CostFlowSigningSdk.ps1": "381efbe9512ddcb153fe67a7064eeff1a6ca886bfc6db2f9cf44fbd960147a6c",
    "scripts/cloud_signing_input_inspection.py": "5b7e4ce002d54bdad4615476dfa62b39ce5fdeb99382b5211f90bdb08afd5547",
    "scripts/cloud_signing_policy.json": "1565367b851c7aa7e2f889d8b31643d3dad70eada6ddc178ae4efd5cd4549d75",
    "scripts/release_signing_preflight.py": "1af6559729d68eb2031891ab32085a9d3dde3bd3880a6883bed74188bac96304",
}
LIMITS = {"job_minutes": 30, "max_weighted_minutes": 60, "max_jobs": 1, "max_attempts": 1,
          "transport_bytes": 249561088, "upload_bytes": 251658240, "retention_days": 1,
          "max_incremental_usd": 0, "application_execution_allowed": False,
          "installer_execution_allowed": False, "machine_trust_allowed": False}


def pending_approval() -> dict:
    """Public-only disabled candidate; existing stored PFX is never requested again."""
    original = gate._json(ROOT / "scripts/cloud_signing_approval.json",
                          gate._sha256(ROOT / "scripts/cloud_signing_approval.json"))
    native = native_receipt()
    custody, signing = original["custody"], original["signing"]
    custody.update(pfx_sha256="1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69", pfx_bytes=4540)
    signing.update(native_rehearsal_sha256="1cd6031f8739dfb5e48739adfc389ecc13ca432a0c90dfd4f5075896d24d5548",
                   signtool_sha256=native["sdk"]["tool"]["sha256_before"],
                   trust={"mode": trust.INTERNAL_MODE, "root_sha256": trust.ROOT_SHA256,
                          "repository": gate.SIGNING_REPOSITORY, "runner": "windows-2025",
                          "location": "CurrentUser", "store": "Root", "max_jobs": 1, "max_attempts": 1,
                          "remove_only_new_exact_context": True, **trust.INTERNAL_VERIFICATION,
                          "native_rehearsal_sha256": "fb232d85863ff1bbdc0e9560c4dafd63d9f72e258522920fd506a04aac9ccb4d"})
    return {"schema": SCHEMA, "enabled": False, "repository": gate.SIGNING_REPOSITORY,
            "implementation": {"commit": "", "tree": ""}, "source": native["input"]["source"],
            "policy_sha256": INTAKE_FILES["scripts/cloud_signing_policy.json"],
            "internal_manifest_sha256": native["input"]["internal_manifest_sha256"],
            "payload_inventory_sha256": native["input"]["payload_inventory_sha256"],
            "inspection_receipt_sha256": RECEIPT_SHA256, "custody": custody, "signing": signing,
            "confirmation": original["confirmation"], "qualification": copy.deepcopy(inspection.FALSE),
            "promotion_allowed": False, "limits": copy.deepcopy(LIMITS)}


def native_receipt(root: Path = ROOT) -> dict:
    value = gate._json(root / RECEIPT, RECEIPT_SHA256)
    gate._require(value["passed"] is True and value["internal_input_inspection_ready"] is True
                  and value["implementation"] == INTAKE_SOURCE
                  and value["input"]["passed"] is True and value["sdk"]["passed"] is True
                  and all(value[k] is False for k in inspection.FALSE), "Sealed native intake required")
    inspection.verify_sdk(value["sdk"]["tool"])
    return value


def input_contract(policy: dict, manifest: dict) -> dict:
    gate.check_policy(policy)
    observed = native_receipt()["input"]
    gate._require(set(manifest) == {"schema", "scope", "source", "recipe_sha256", "producer", "artifact",
                  "source_archive", "files", "sign_targets", "original_evidence", "qualification"}
                  and manifest["schema"] == "costflow.internal_test_signing_input.v1"
                  and manifest["scope"] == "existing-v5-internal-test-only"
                  and manifest["source"] == policy["source"] == observed["source"]
                  and manifest["recipe_sha256"] == policy["recipe_sha256"]
                  and inspection.digest(inspection.encoded(manifest)) == observed["internal_manifest_sha256"]
                  and inspection.digest(inspection.encoded(manifest["files"])) == observed["payload_inventory_sha256"]
                  and manifest["qualification"] == inspection.FALSE
                  and manifest["sign_targets"] == ["CostFlow.exe"], "Exact native internal input required")
    rows = gate._declared_inventory(manifest["files"])
    gate._require(len(rows) == observed["payload_files"]
                  and sum(row["bytes"] for row in rows.values()) == observed["payload_bytes"]
                  and rows["CostFlow.exe"] == {k: observed["sign_targets"][0][k] for k in ("path", "bytes", "sha256")}
                  and all(manifest[k] == observed[k] for k in
                          ("producer", "artifact", "source_archive", "original_evidence")),
                  "Native source/inventory/target identity differs")
    return rows


def verify_input(policy: dict, manifest: dict, payload: Path, source: Path) -> dict:
    input_contract(policy, manifest)
    gate._inventory(manifest["files"], payload)
    gate._ordinary(source)
    gate._require(source.stat().st_size == manifest["source_archive"]["bytes"]
                  and gate._sha256(source) == manifest["source_archive"]["sha256"], "Original source bytes differ")
    gate.verify_source_archive(policy, source)
    # The main's exact native-observed SHA binds its unsigned x64 PE header too.
    # Reconstruction parses that header with the frozen parser; no second parser.
    return {"internal_input_consistent": True, **gate._disabled()}


def verify_provenance(run: dict, artifact: dict) -> None:
    observed = native_receipt()["input"]
    producer, original = observed["producer"], observed["artifact"]
    gate._require(type(run["id"]) is int and run["id"] == producer["run_id"]
                  and type(run["run_attempt"]) is int and run["run_attempt"] == 1
                  and run["event"] == "push" and run["status"] == "completed" and run["conclusion"] == "success"
                  and run["head_sha"] == producer["workflow_commit"] and run["head_branch"] == producer["branch"]
                  and run["path"] == producer["workflow_path"]
                  and run["actor"]["login"] == run["triggering_actor"]["login"] == "justintanghx"
                  and run["repository"]["full_name"] == run["head_repository"]["full_name"] == gate.REPOSITORY
                  and type(artifact["id"]) is int and artifact["id"] == original["id"]
                  and artifact["expired"] is False and artifact["name"] == original["name"]
                  and type(artifact["size_in_bytes"]) is int and artifact["size_in_bytes"] == original["bytes"]
                  and artifact["digest"] == "sha256:" + original["sha256"]
                  and artifact["workflow_run"]["id"] == run["id"]
                  and artifact["workflow_run"]["head_sha"] == run["head_sha"]
                  and artifact["workflow_run"]["head_branch"] == run["head_branch"],
                  "Same native-inspected original producer/artifact required")


def check_approval(policy: dict, approval: dict, context: dict, *, executable: bool = True) -> None:
    gate.check_policy(policy)
    observed = native_receipt()
    gate._require(gate._same(policy, gate._json(ROOT / "scripts/cloud_signing_policy.json",
                  INTAKE_FILES["scripts/cloud_signing_policy.json"])), "Native-inspected exact policy required")
    gate._require(set(approval) == {"schema", "enabled", "repository", "implementation", "source",
                  "policy_sha256", "internal_manifest_sha256", "payload_inventory_sha256", "inspection_receipt_sha256",
                  "custody", "signing", "confirmation", "qualification", "promotion_allowed", "limits"}
                  and approval["schema"] == SCHEMA and approval["enabled"] is executable
                  and approval["repository"] == gate.SIGNING_REPOSITORY
                  and approval["policy_sha256"] == INTAKE_FILES["scripts/cloud_signing_policy.json"]
                  and approval["source"] == policy["source"] == observed["input"]["source"]
                  and approval["inspection_receipt_sha256"] == RECEIPT_SHA256
                  and approval["internal_manifest_sha256"] == observed["input"]["internal_manifest_sha256"]
                  and approval["payload_inventory_sha256"] == observed["input"]["payload_inventory_sha256"]
                  and gate._same(approval["qualification"], inspection.FALSE)
                  and approval["promotion_allowed"] is False and gate._same(approval["limits"], LIMITS)
                  and approval["signing"]["signtool_path"] == observed["sdk"]["tool"]["path"]
                  and approval["signing"]["signtool_sha256"] == observed["sdk"]["tool"]["sha256_before"]
                  and approval["signing"]["trust"]["mode"] == trust.INTERNAL_MODE,
                  "Explicit bounded internal-test approval required")
    gate._require(approval["custody"]["pfx_sha256"] == "1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69"
                  and type(approval["custody"]["pfx_bytes"]) is int and approval["custody"]["pfx_bytes"] == 4540
                  and approval["signing"]["native_rehearsal_sha256"] == "1cd6031f8739dfb5e48739adfc389ecc13ca432a0c90dfd4f5075896d24d5548"
                  and approval["signing"]["trust"]["native_rehearsal_sha256"] == "fb232d85863ff1bbdc0e9560c4dafd63d9f72e258522920fd506a04aac9ccb4d",
                  "Existing owner storage and accepted native rehearsals required")
    trust.check_trust_policy(approval["signing"]["trust"])
    if executable:
        gate.verify_owner_authority(policy, approval, context, expected_ref=REF)
        gate._require(approval["confirmation"]["approved"] is True, "Exact temporary Root confirmation required")
    else:
        gate._require(approval["custody"]["approved"] is False and approval["signing"]["approved"] is False
                      and approval["confirmation"]["approved"] is False,
                      "Unapproved preparation must remain disabled")


def verify_approval(policy: dict, manifest: dict, approval: dict, root: Path,
                    context: dict, run: dict, artifact: dict) -> dict:
    check_approval(policy, approval, context)
    verify_provenance(run, artifact)
    gate._require(gate._sha256(root / MANIFEST) == approval["internal_manifest_sha256"], "Internal manifest bytes differ")
    verify_input(policy, manifest, root / "payload", root / "source.zip")
    for descriptor in manifest["original_evidence"]:
        path = root / descriptor["path"]
        gate._ordinary(path)
        gate._require(path.stat().st_size == descriptor["bytes"] and gate._sha256(path) == descriptor["sha256"],
                      "Original evidence bytes differ")
    sdk_path = root.parent / "costflow-signing-api/sdk.json"
    sdk = gate._json(sdk_path, gate._sha256(sdk_path))
    gate._require(sdk["passed"] is True and sdk["cleanup_diagnostic"] is None
                  and sdk["tool"] == native_receipt()["sdk"]["tool"], "Actual SDK differs from inspected SDK")
    inspection.verify_sdk(sdk["tool"])
    return {"internal_approval_consistent": True, **gate._disabled()}


def verify_readback(policy: dict, receipt: dict, root: Path, unsigned: dict, unsigned_sha256: str) -> dict:
    rows = input_contract(policy, unsigned)
    gate._require(receipt.get("schema") == READBACK
                  and unsigned_sha256 == native_receipt()["input"]["internal_manifest_sha256"],
                  "Explicit internal native readback required")
    return gate._verify_readback_records(policy, receipt, root, unsigned, unsigned_sha256, rows,
                                         internal_schema=READBACK)


def verify_publication(policy: dict, receipt: dict, root: Path, unsigned: dict, unsigned_sha256: str,
                       result: dict, approval_sha256: str, readback_sha256: str) -> dict:
    verify_readback(policy, receipt, root, unsigned, unsigned_sha256)
    return gate._verify_publication_result(policy, unsigned, unsigned_sha256, result, approval_sha256,
                                           readback_sha256, result_schema=RESULT)


# A separate Python process imports only the exact previously qualified checkout.
# This is a fixed pure-function call, not a fake inspection allocation or a build.
RECONSTRUCT = r'''
import hashlib, json, os, stat, subprocess, sys, zipfile
from pathlib import Path
frozen, outer, scratch, selected = map(Path, sys.argv[1:5])
pins = json.loads(selected.read_bytes())
assert not any((name.startswith("GIT_") and name != "GIT_PAGER") or name in ("PYTHONPATH", "PYTHONHOME") for name in os.environ)
git = lambda *args: subprocess.check_output(["git", "--no-pager", "-c", "core.fsmonitor=false", "-C", str(frozen), *args]).decode().strip()
assert git("rev-parse", "HEAD") == pins["implementation"]["commit"]
assert git("rev-parse", "HEAD^{tree}") == pins["implementation"]["tree"]
assert not git("status", "--porcelain", "--untracked-files=all", "--ignored")
for name, sha in pins["files"].items():
    path = frozen / name
    assert not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents))
    assert stat.S_ISREG(path.lstat().st_mode)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == sha
initializer = frozen / "costflow/services/__init__.py"
assert stat.S_ISREG(initializer.lstat().st_mode)
assert not any(p.is_symlink() or p.is_junction() for p in (initializer, *initializer.parents))
assert initializer.read_bytes() in (b"\n", b"\r\n")
sys.dont_write_bytecode = True
sys.path.insert(0, str(frozen))
from scripts import cloud_signing_input_inspection as c
policy = c.gate._json(frozen / "scripts/cloud_signing_policy.json", pins["files"]["scripts/cloud_signing_policy.json"])
manifest, target = c.inspect_archive(outer, scratch, policy)
expected = pins["input"]
c.require(c.digest(c.encoded(manifest)) == expected["internal_manifest_sha256"], "INTERNAL_MANIFEST_DIFFERS")
c.require(c.digest(c.encoded(manifest["files"])) == expected["payload_inventory_sha256"], "INTERNAL_INVENTORY_DIFFERS")
c.require(target == expected["sign_targets"][0], "INTERNAL_TARGET_DIFFERS")
with (scratch / "internal-input.json").open("xb") as output:
    output.write(c.encoded(manifest))
payload = scratch / "payload"
payload.mkdir()
with zipfile.ZipFile(scratch / "unsigned-product.zip") as archive:
    for row in manifest["files"]:
        # inspect_archive already validated the exact set, paths, types and hashes.
        path = payload / row["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        with archive.open("payload/" + row["path"]) as source, path.open("xb") as output:
            copied = 0
            while chunk := source.read(1024 * 1024):
                copied += len(chunk)
                c.require(copied <= row["bytes"], "INTERNAL_EXTRACT_LENGTH")
                output.write(chunk)
        c.require(copied == row["bytes"] and c.gate._sha256(path) == row["sha256"], "INTERNAL_EXTRACT_HASH")
    (scratch / "evidence").mkdir()
    for row in manifest["original_evidence"]:
        c.copy_member(archive, row["path"], scratch / row["path"], c.LIMITS["metadata_bytes"])
c.gate._inventory(manifest["files"], payload)
c.require(c.gate._sha256(outer) == c.ARTIFACT["sha256"], "INTERNAL_ORIGINAL_CHANGED")
'''


def reconstruct(frozen: Path, outer: Path, scratch: Path, api: Path) -> None:
    verify_provenance(gate._json(api / "run.json", gate._sha256(api / "run.json")),
                      gate._json(api / "artifact.json", gate._sha256(api / "artifact.json")))
    selected = api / "internal-reconstruction.json"
    with selected.open("xb") as stream:
        stream.write(inspection.encoded({"implementation": INTAKE_SOURCE, "files": INTAKE_FILES,
                                         "input": native_receipt()["input"]}))
    completed = subprocess.run([sys.executable, "-I", "-c", RECONSTRUCT, str(frozen), str(outer),
                                str(scratch), str(selected)], capture_output=True, timeout=300, check=False)
    gate._require(completed.returncode == 0, "Frozen original-package reconstruction rejected")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "cms":
        return gate.main(argv)
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    parser.add_argument("mode", choices=("input", "approval", "readback", "publication", "reconstruct"))
    for name in ("policy", "manifest", "artifact-root", "source-archive", "unsigned-manifest", "approval", "context",
                 "run", "artifact", "result", "frozen-root", "outer", "api-root"):
        parser.add_argument("--" + name, type=Path)
    for name in ("policy-sha256", "manifest-sha256", "unsigned-manifest-sha256", "approval-sha256"):
        parser.add_argument("--" + name)
    try:
        args = parser.parse_args(argv)
        if args.mode == "reconstruct":
            reconstruct(args.frozen_root, args.outer, args.artifact_root, args.api_root)
            result = {"internal_reconstruction_complete": True, **gate._disabled()}
        else:
            policy = gate._json(args.policy, args.policy_sha256)
            manifest = gate._json(args.manifest, args.manifest_sha256)
            if args.mode == "input":
                result = verify_input(policy, manifest, args.artifact_root, args.source_archive)
            elif args.mode == "approval":
                approval = gate._json(args.approval, args.approval_sha256)
                result = verify_approval(policy, manifest, approval, args.artifact_root,
                    gate._json(args.context, gate._sha256(args.context)),
                    gate._json(args.run, gate._sha256(args.run)), gate._json(args.artifact, gate._sha256(args.artifact)))
            else:
                unsigned = gate._json(args.unsigned_manifest, args.unsigned_manifest_sha256)
                if args.mode == "readback":
                    result = verify_readback(policy, manifest, args.artifact_root, unsigned, args.unsigned_manifest_sha256)
                else:
                    result = verify_publication(policy, manifest, args.artifact_root, unsigned,
                        args.unsigned_manifest_sha256, gate._json(args.result, gate._sha256(args.result)),
                        args.approval_sha256, args.manifest_sha256)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (Exception, SystemExit):
        print('{"internal_test_consistent":false,"signing_allowed":false,"promotion_allowed":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

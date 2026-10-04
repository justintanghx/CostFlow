"""One bounded v5 artifact consumer; no build, input execution, trust or keys."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costflow.services.package_content import _safe_member  # noqa: E402
from scripts import release_signing_preflight as gate  # noqa: E402

REF = "refs/heads/cloud/signing-input-inspection-activation-v2"
WORKFLOW = ".github/workflows/cloud-signing-input-inspection.yml"
SOURCE = {"commit": "550d14fbfb4d90867b66c639fff75237c456020d",
          "tree": "836b8ae9d03b987b198cbaef4976bde835dd3bcf"}
PRODUCER = {"run_id": 37156911118, "run_attempt": 1, "event": "push",
            "workflow_commit": "09d0102fc618858f22056721b1a2ae3ac2055b41",
            "workflow_path": ".github/workflows/cloud-unsigned-product.yml",
            "branch": "cloud/unsigned-product-activation-v5"}
ARTIFACT = {"id": 11285802911, "name": "costflow-unsigned-product", "bytes": 196646150,
            "sha256": "05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0"}
TRANSPORT = {"bytes": 196645996,
             "sha256": "e643ffd2e8b28aca4632747c220923f38075ba79d3da58495dad3eb15d47adf2",
             "members": 3113}
METADATA = {"experiment.json", "policy.json", "evidence/identity.json",
            "evidence/unsigned-build.json", "evidence/self-test.txt",
            "package-metadata/[Content_Types].xml"}
LIMITS = {"job_minutes": 10, "max_weighted_minutes": 20, "max_runs": 1, "max_attempts": 1,
          "payload_bytes": 1073741824, "source_archive_bytes": 134217728,
          "metadata_bytes": 1048576, "receipt_bytes": 65536, "upload_bytes": 131072,
          "retention_days": 1, "max_incremental_usd": 0}
SDK_PATH = "C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe"
FALSE = {"product_acceptance_qualified": False, "release_qualified": False,
         "signing_qualified": False, "timestamp_qualified": False, "cleanup_qualified": False,
         "promotion_allowed": False, "key_operations_performed": False,
         "input_application_executed": False, "trust_store_changed": False}
FILES = {WORKFLOW, "scripts/cloud_signing_input_inspection.py",
         "scripts/Measure-CostFlowSigningSdk.ps1", "scripts/cloud_signing_policy.json",
         "scripts/release_signing_preflight.py", "costflow/__init__.py",
         "costflow/services/package_content.py"}


def require(value, code):
    gate._require(value, code, code)


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, timeout=20).decode().strip()


def packet(root=ROOT):
    require(not git(root, "status", "--porcelain"), "INSPECTION_IMPLEMENTATION_DIRTY")
    return {"schema": "costflow.signing_input_inspection_approval.v1", "enabled": False,
            "repository": gate.REPOSITORY, "owner": "justintanghx",
            "implementation": {"commit": git(root, "rev-parse", "HEAD"),
                               "tree": git(root, "rev-parse", "HEAD^{tree}")},
            "files": {name: gate._sha256(root / name) for name in sorted(FILES)},
            "activation": {"ref": REF, "workflow_path": WORKFLOW}, "limits": LIMITS,
            "input": {"source": SOURCE, "producer": PRODUCER, "artifact": ARTIFACT,
                      "transport": TRANSPORT, "sign_targets": ["CostFlow.exe"]},
            "zero_spend": {"approved": False, "evidence_sha256": ""}}


def verify_allocation(approval, context, history, root=ROOT):
    expected = packet(root)
    expected.update(enabled=True, zero_spend={"approved": True,
                                             "evidence_sha256": approval.get("zero_spend", {}).get("evidence_sha256")})
    require(gate._same(approval, expected)
            and gate._hex(expected["zero_spend"]["evidence_sha256"]), "INSPECTION_ALLOCATION_DIFFERS")
    require(context.get("FROZEN_IMPLEMENTATION_SHA") == expected["implementation"]["commit"]
            and context.get("FROZEN_IMPLEMENTATION_TREE") == expected["implementation"]["tree"],
            "INSPECTION_CHECKOUT_PINS_DIFFER")
    fixed = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": gate.REPOSITORY,
             "GITHUB_EVENT_NAME": "push", "GITHUB_REF": REF, "GITHUB_JOB": "input_inspection",
             "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
             "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted"}
    require(sys.platform == "win32" and all(context.get(k) == v for k, v in fixed.items()),
            "INSPECTION_OWNER_HOSTED_CONTEXT_DIFFERS")
    activation = context.get("GITHUB_SHA")
    require(gate._hex(activation, 40) and context.get("GITHUB_WORKFLOW_SHA") == activation,
            "INSPECTION_ACTIVATION_DIFFERS")
    event_path = Path(context["GITHUB_EVENT_PATH"])
    event = gate._json(event_path, gate._sha256(event_path))
    require(all(gate._same(event.get(k), v) for k, v in {
        "created": True, "deleted": False, "forced": False, "before": "0" * 40,
        "after": activation, "ref": REF}.items()), "INSPECTION_FRESH_PUSH_REQUIRED")
    runs = history.get("workflow_runs")
    require(history.get("total_count") == 1 and isinstance(runs, list) and len(runs) == 1,
            "INSPECTION_ALLOCATION_CONSUMED")
    run = runs[0]
    require(str(run.get("id")) == context.get("GITHUB_RUN_ID") and type(run.get("run_attempt")) is int
            and run["run_attempt"] == 1 and run.get("event") == "push" and run.get("head_sha") == activation
            and run.get("head_branch") == REF.removeprefix("refs/heads/") and run.get("path") == WORKFLOW
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx",
            "INSPECTION_CURRENT_RUN_DIFFERS")


def verify_provenance(run, artifact, source):
    require(type(run.get("id")) is int and run["id"] == PRODUCER["run_id"]
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "push" and run.get("status") == "completed"
            and run.get("conclusion") == "success" and run.get("head_sha") == PRODUCER["workflow_commit"]
            and run.get("head_branch") == PRODUCER["branch"] and run.get("path") == PRODUCER["workflow_path"]
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx"
            and run.get("repository", {}).get("full_name") == run.get("head_repository", {}).get("full_name") == gate.REPOSITORY
            and run["repository"].get("id") == run["head_repository"].get("id") == 1250301815,
            "INSPECTION_PRODUCER_DIFFERS")
    arun = artifact.get("workflow_run", {})
    require(all(gate._same(artifact.get(k), v) for k, v in {
        "id": ARTIFACT["id"], "name": ARTIFACT["name"], "size_in_bytes": ARTIFACT["bytes"],
        "digest": "sha256:" + ARTIFACT["sha256"], "expired": False}.items())
        and all(gate._same(arun.get(k), v) for k, v in {
            "id": PRODUCER["run_id"], "head_sha": PRODUCER["workflow_commit"],
            "head_branch": PRODUCER["branch"], "repository_id": 1250301815,
            "head_repository_id": 1250301815}.items()), "INSPECTION_ARTIFACT_DIFFERS")
    require(source.get("sha") == SOURCE["commit"] and source.get("tree", {}).get("sha") == SOURCE["tree"],
            "INSPECTION_SOURCE_TREE_DIFFERS")


def bounded_zip(path, count, total):
    """Use the existing Windows name/type validator before any member read."""
    gate._ordinary(path)
    with zipfile.ZipFile(path) as z:
        rows = z.infolist()
        require(len(rows) == count and sum(r.file_size for r in rows) <= total, "INSPECTION_ZIP_CAP")
        names = set()
        for row in rows:
            _safe_member(row)
            reason = gate._inventory_path_reason(row.filename)
            require(reason is None and row.filename.casefold() not in names, "INSPECTION_ZIP_PATH")
            names.add(row.filename.casefold())
            require(not row.is_dir() and row.file_size > 0
                    and stat.S_IFMT(row.external_attr >> 16) in {0, stat.S_IFREG}
                    and row.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}, "INSPECTION_ZIP_TYPE")
            public_ca = row.filename == "payload/_internal/certifi/cacert.pem"
            require(Path(row.filename).suffix.lower() not in gate.PRIVATE_SUFFIXES or public_ca,
                    "INSPECTION_PRIVATE_MEMBER")
        return {r.filename: r for r in rows}


def copy_member(z, name, target, cap):
    info = z.getinfo(name)
    require(0 < info.file_size <= cap, "INSPECTION_MEMBER_CAP")
    with z.open(info) as src, target.open("xb") as dst:
        while chunk := src.read(1024 * 1024):
            dst.write(chunk)
    require(target.stat().st_size == info.file_size, "INSPECTION_MEMBER_LENGTH")


def json_member(z, name):
    require(0 < z.getinfo(name).file_size <= LIMITS["metadata_bytes"], "INSPECTION_METADATA_CAP")
    raw = z.read(name)
    value = json.loads(raw, object_pairs_hook=gate._unique_object, parse_constant=gate._nonfinite_json)
    require(isinstance(value, dict), "INSPECTION_METADATA_OBJECT")
    return value, {"path": name, "bytes": len(raw), "sha256": digest(raw)}


def unsigned_pe(z):
    """Read only the owned main PE header; never launch a candidate or SDK tool."""
    info = z.getinfo("payload/CostFlow.exe")
    with z.open(info) as f:
        dos = f.read(64)
        require(len(dos) == 64 and dos[:2] == b"MZ", "INSPECTION_MAIN_PE_DOS")
        offset = struct.unpack_from("<I", dos, 60)[0]
        require(64 <= offset <= 65536 and offset + 264 <= info.file_size, "INSPECTION_MAIN_PE_OFFSET")
        f.seek(offset)
        header = f.read(264)
    require(len(header) == 264 and header[:4] == b"PE\0\0", "INSPECTION_MAIN_PE_SIGNATURE")
    machine, sections, _, _, _, optional, flags = struct.unpack_from("<HHIIIHH", header, 4)
    require(machine == 0x8664 and 0 < sections <= 96 and optional >= 240
            and flags & 2 and not flags & 0x2000 and struct.unpack_from("<H", header, 24)[0] == 0x20B,
            "INSPECTION_MAIN_PE_X64")
    directories = struct.unpack_from("<I", header, 24 + 108)[0]
    require(directories >= 5 and struct.unpack_from("<II", header, 24 + 112 + 32) == (0, 0),
            "INSPECTION_MAIN_ALREADY_SIGNED")
    return {"machine": "x64", "optional_header": "PE32+", "certificate_table_absent": True}


def inspect_archive(outer, scratch, policy):
    gate.check_policy(policy)
    require(policy["source"]["commit"] == SOURCE["commit"] and policy["source"]["tree"] == SOURCE["tree"]
            and policy["source"]["release_version"] == "2.4.7-rc.1", "INSPECTION_POLICY_SOURCE")
    require(outer.stat().st_size == ARTIFACT["bytes"] and gate._sha256(outer) == ARTIFACT["sha256"],
            "INSPECTION_OUTER_BYTES")
    members = bounded_zip(outer, 1, TRANSPORT["bytes"])
    require(set(members) == {"unsigned-product.zip"}, "INSPECTION_OUTER_MEMBER")
    require(not scratch.exists(), "INSPECTION_SCRATCH_EXISTS")
    require(not any(p.is_symlink() or p.is_junction() for p in scratch.parents), "INSPECTION_SCRATCH_LINK")
    scratch.mkdir()
    inner = scratch / "unsigned-product.zip"
    with zipfile.ZipFile(outer) as z:
        copy_member(z, "unsigned-product.zip", inner, TRANSPORT["bytes"])
    require(inner.stat().st_size == TRANSPORT["bytes"] and gate._sha256(inner) == TRANSPORT["sha256"],
            "INSPECTION_TRANSPORT_BYTES")
    infos = bounded_zip(inner, TRANSPORT["members"], LIMITS["payload_bytes"]
                        + LIMITS["source_archive_bytes"] + len(METADATA) * LIMITS["metadata_bytes"])
    with zipfile.ZipFile(inner) as z:
        experiment, exp_row = json_member(z, "experiment.json")
        actual_policy, policy_row = json_member(z, "policy.json")
        require(gate._same(actual_policy, policy), "INSPECTION_TRANSPORT_POLICY")
        require(experiment.get("schema") == "costflow.unsigned_product_result.v1"
                and experiment.get("passed") is True and experiment.get("source") == SOURCE
                and experiment.get("version") == "2.4.7-rc.1" and experiment.get("product_code_used") is True
                and experiment.get("self_test_executed") is True,
                "INSPECTION_EXPERIMENT_IDENTITY")
        require(all(experiment.get(k) is False for k in (
            "release_qualified", "signed_qualified", "real_signing_qualified", "product_acceptance_qualified",
            "inno_full_setup_qualified", "installer_executed", "trust_store_changed", "key_operations_performed",
            "signing_allowed", "signing_intake_eligible", "production_changed")), "INSPECTION_EXPERIMENT_SCOPE")
        build = experiment.get("build", {})
        require(all(gate._same(build.get(k), v) for k, v in {
            "repository": gate.REPOSITORY, "event": "push", "workflow_commit": PRODUCER["workflow_commit"],
            "actor": "justintanghx", "run_id": str(PRODUCER["run_id"]), "run_attempt": 1,
            "python": "3.13.7"}.items()), "INSPECTION_BUILD_IDENTITY")
        rows = experiment.get("payload")
        declared = gate._declared_inventory(rows)
        require(sum(r["bytes"] for r in rows) <= LIMITS["payload_bytes"], "INSPECTION_PAYLOAD_CAP")
        require(set(infos) == {"payload/" + name for name in declared} | METADATA | {"source.zip"},
                "INSPECTION_MEMBER_COVERAGE")
        identity, identity_row = json_member(z, "evidence/identity.json")
        unsigned, unsigned_row = json_member(z, "evidence/unsigned-build.json")
        require(z.getinfo("evidence/self-test.txt").file_size <= LIMITS["metadata_bytes"], "INSPECTION_SELFTEST_CAP")
        selftest = z.read("evidence/self-test.txt")
        selftest_row = {"path": "evidence/self-test.txt", "bytes": len(selftest), "sha256": digest(selftest)}
        require(all(gate._same(identity.get(k), v) for k, v in {
            "head": SOURCE["commit"], "tree": SOURCE["tree"], "dirty": False, "release_qualified": False,
            "command": "build-unsigned", "platform": "win32", "python": "3.13.7"}.items()),
            "INSPECTION_ORIGINAL_SOURCE")
        main = declared.get("CostFlow.exe")
        require(main is not None and unsigned.get("schema") == "costflow.unsigned_build.v1"
                and unsigned.get("source") == SOURCE and unsigned.get("release_qualified") is False
                and unsigned.get("self_test_sha256") == digest(selftest)
                and selftest.splitlines() and selftest.splitlines()[-1] == b"SELFTEST_OK"
                and b"SELFTEST_FAILED" not in selftest
                and unsigned.get("executable") == {"name": "CostFlow.exe", "bytes": main["bytes"], "sha256": main["sha256"]},
                "INSPECTION_ORIGINAL_BUILD_SELFTEST")
        require(z.getinfo("payload/_internal/_baked_version.txt").file_size <= 128
                and z.read("payload/_internal/_baked_version.txt").strip() == b"2.4.7-rc.1", "INSPECTION_BAKED_VERSION")
        source = scratch / "source.zip"
        copy_member(z, "source.zip", source, LIMITS["source_archive_bytes"])
        gate.verify_source_archive(policy, source)
        additions = [exp_row, policy_row, identity_row, unsigned_row, selftest_row,
                     {"path": "source.zip", "bytes": source.stat().st_size, "sha256": gate._sha256(source)}]
        xml = "package-metadata/[Content_Types].xml"
        require(z.getinfo(xml).file_size <= LIMITS["metadata_bytes"], "INSPECTION_XML_CAP")
        raw = z.read(xml)
        additions.append({"path": xml, "bytes": len(raw), "sha256": digest(raw)})
        ca = "payload/_internal/certifi/cacert.pem"
        if ca in infos:
            ca_dir = scratch / "_internal/certifi"
            ca_dir.mkdir(parents=True)
            ca_path = ca_dir / "cacert.pem"
            copy_member(z, ca, ca_path, gate.MAX_JSON)
            gate._ordinary(ca_path, public_ca_bundle=True)
        pe = unsigned_pe(z)
    # Shared checker reopens every CRC/hash and preserves all ZIP security rules.
    gate.verify_packaged_tree({"files": [{**r, "path": "payload/" + r["path"]} for r in rows]},
                              inner, "update", additions)
    require(gate._sha256(outer) == ARTIFACT["sha256"] and gate._sha256(inner) == TRANSPORT["sha256"],
            "INSPECTION_ARCHIVE_CHANGED")
    manifest = {"schema": "costflow.internal_test_signing_input.v1", "scope": "existing-v5-internal-test-only",
                "source": policy["source"], "recipe_sha256": policy["recipe_sha256"],
                "producer": PRODUCER, "artifact": {**ARTIFACT, "transport": TRANSPORT},
                "source_archive": {"bytes": source.stat().st_size, "sha256": gate._sha256(source)},
                "files": sorted(rows, key=lambda r: r["path"]), "sign_targets": ["CostFlow.exe"],
                "original_evidence": [identity_row, unsigned_row, selftest_row], "qualification": FALSE}
    return manifest, {**main, "pe": pe}


def verify_sdk(value):
    fields = {"schema", "path", "bytes", "sha256_before", "sha256_after", "status", "signature_type",
              "subject", "issuer", "thumbprint", "certificate_sha256", "code_signing_eku",
              "file_version", "product_version", "machine", "image_os", "image_version"}
    require(set(value) == fields and value["schema"] == "costflow.signing_sdk_observation.v1"
            and value["path"] == SDK_PATH and type(value["bytes"]) is int and 0 < value["bytes"] <= 16777216
            and gate._hex(value["sha256_before"]) and value["sha256_before"] == value["sha256_after"]
            and value["status"] == "Valid" and value["signature_type"] in {"Authenticode", "Catalog"}
            and isinstance(value["subject"], str)
            and re.search(r"(?:^|, )O=Microsoft Corporation(?:,|$)", value["subject"]) is not None
            and value["code_signing_eku"] is True
            and gate._hex(value["certificate_sha256"]) and value["machine"] == "x64"
            and isinstance(value["thumbprint"], str) and re.fullmatch(r"[0-9A-F]{40}", value["thumbprint"])
            and all(isinstance(value[k], str) and 0 < len(value[k]) <= 512 for k in
                    ("subject", "issuer", "file_version", "product_version", "image_os", "image_version"))
            and value["file_version"].startswith("10.0.26100.")
            and value["product_version"].startswith("10.0.26100."),
            "INSPECTION_MICROSOFT_SDK_DIFFERS")
    return value


def write_receipt(path, value):
    raw = encoded(value)
    require(len(raw) <= LIMITS["receipt_bytes"], "INSPECTION_RECEIPT_CAP")
    with path.open("xb") as f:
        f.write(raw)
    require(gate._sha256(path) == digest(raw), "INSPECTION_RECEIPT_CHANGED")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["packet", "preflight", "inspect"])
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--approval-sha256")
    parser.add_argument("--api-root", type=Path)
    parser.add_argument("--outer", type=Path)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.mode == "packet":
            print(json.dumps(packet(), indent=2))
            return 0
        approval = gate._json(args.approval, args.approval_sha256)
        records = {name: gate._json(args.api_root / (name + ".json"), gate._sha256(args.api_root / (name + ".json")))
                   for name in ("run", "artifact", "source", "history")}
        verify_allocation(approval, os.environ, records["history"])
        verify_provenance(records["run"], records["artifact"], records["source"])
        if args.mode == "preflight":
            print('{"preflight_passed":true,"signing_allowed":false}')
            return 0
        require(not any(name in os.environ for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD")),
                "INSPECTION_PRIVATE_ENV_REFUSED")
        policy_path = ROOT / "scripts/cloud_signing_policy.json"
        policy = gate._json(policy_path, approval["files"]["scripts/cloud_signing_policy.json"])
        manifest, target = inspect_archive(args.outer, args.scratch, policy)
        sdk = verify_sdk(gate._json(args.sdk, gate._sha256(args.sdk)))
        manifest_raw = encoded(manifest)
        (args.scratch / "internal-input.json").write_bytes(manifest_raw)
        receipt = {"schema": "costflow.internal_test_input_inspection.v1", "passed": True,
                   "internal_input_inspection_ready": True, "scope": manifest["scope"],
                   "approval_sha256": args.approval_sha256, "implementation": approval["implementation"],
                   "consumer": {"run_id": os.environ["GITHUB_RUN_ID"], "workflow_sha": os.environ["GITHUB_WORKFLOW_SHA"]},
                   "producer": PRODUCER, "artifact": manifest["artifact"], "source": manifest["source"],
                   "source_archive": manifest["source_archive"], "internal_manifest_sha256": digest(manifest_raw),
                   "payload_inventory_sha256": digest(encoded(manifest["files"])), "payload_files": len(manifest["files"]),
                   "payload_bytes": sum(r["bytes"] for r in manifest["files"]), "sign_targets": [target],
                   "original_evidence": manifest["original_evidence"], "sdk": sdk,
                   "api_record_sha256": {k: gate._sha256(args.api_root / (k + ".json")) for k in records}, **FALSE}
        write_receipt(args.receipt, receipt)
        print('{"input_inspection_passed":true,"signing_allowed":false}')
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError,
            zipfile.BadZipFile, EOFError, struct.error) as error:
        result = {"schema": "costflow.internal_test_input_inspection.v1", "passed": False,
                  "internal_input_inspection_ready": False, "failure_code": gate._rejection_code(error), **FALSE}
        if args.receipt and not args.receipt.exists():
            write_receipt(args.receipt, result)
        print(encoded(result).decode().strip())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

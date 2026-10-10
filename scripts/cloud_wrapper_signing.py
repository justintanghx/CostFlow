"""Separately disabled wrapper intake and native-result adapter.

No credentials, signing, network or candidate execution in this Python module.
The optional PS wrapper mode reuses the existing native key owner. Owner-selected
API snapshots are consistency inputs, not independently authenticated evidence.
Only a fresh, native-verified result can create the importer's wrapper receipt.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import cloud_wrapper_checkpoint as wrapper  # noqa: E402
from scripts import release_signing_preflight as gate  # noqa: E402

POLICY = "scripts/cloud_wrapper_signing_policy.disabled.json"
MODULE = "scripts/cloud_wrapper_signing.py"
ENGINE = "scripts/Invoke-PreparedSigning.ps1"
CODE = {
    MODULE,
    ENGINE,
    POLICY,
    wrapper.MODULE,
    wrapper.VERIFIER,
    "scripts/release_signing_preflight.py",
    "scripts/cloud_windows_signature.py",
    "scripts/cloud_velopack_fixture.py",
}
CI_SHA256 = "b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0"
JOBS = {
    "windows-a",
    "windows-b",
    "windows-c",
    "postgres-server",
    "postgres-publication",
    "postgres-coverage",
}
METADATA = {"run.json", "artifact.json", "ci.json", "history.json", "jobs.json"}
TIMESTAMP = {
    "required": True,
    "protocol": "RFC3161",
    "digest": "sha256",
    "servers": [
        "http://timestamp.digicert.com",
        "http://timestamp.sectigo.com",
        "http://time.certum.pl",
    ],
    "max_attempts": 3,
}


def require(condition, code):
    gate._require(condition, code, code)


def check_policy(policy):
    # Fail before reading payload, approval tools, replay state or credentials.
    require(
        policy.get("enabled") is True
        and policy.get("signing_allowed") is True
        and policy.get("key_handoff_approved") is True,
        "WRAPPER_SIGNING_DISABLED",
    )
    require(
        set(policy)
        == {
            "schema",
            "enabled",
            "signing_allowed",
            "key_handoff_approved",
            "repository",
            "source",
            "signer",
            "timestamp",
            "producer",
            "ci_sha256",
            "promotion_allowed",
        }
        and policy["schema"] == "costflow.wrapper_signing_policy.v1"
        and policy["repository"] == gate.REPOSITORY
        and policy["promotion_allowed"] is False,
        "WRAPPER_POLICY",
    )
    source = policy["source"]
    require(
        isinstance(source, dict)
        and set(source) == {"commit", "tree", "release_version"}
        and gate._hex(source["commit"], 40)
        and gate._hex(source["tree"], 40)
        and isinstance(source["release_version"], str)
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[1-9][0-9]*)?", source["release_version"])
        is not None,
        "WRAPPER_SOURCE_PENDING",
    )
    producer = policy["producer"]
    require(
        isinstance(producer, dict)
        and set(producer) == {"commit", "tree", "ref", "workflow_path", "workflow_sha256"}
        and gate._hex(producer["commit"], 40)
        and gate._hex(producer["tree"], 40)
        and isinstance(producer["ref"], str)
        and producer["ref"].startswith("refs/tags/")
        and re.fullmatch(r"\.github/workflows/[a-z0-9-]+\.yml", producer["workflow_path"] or "")
        is not None
        and gate._hex(producer["workflow_sha256"]),
        "WRAPPER_PRODUCER_PENDING",
    )
    require(
        gate._same(policy["signer"], gate.SIGNER)
        and gate._same(policy["timestamp"], TIMESTAMP)
        and policy["ci_sha256"] == CI_SHA256,
        "WRAPPER_CERTIFICATE_OR_CI",
    )


def target(policy, role):
    require(role in {"stub", "setup", "full_setup"}, "WRAPPER_ROLE")
    return {
        "stub": wrapper.STUB,
        "setup": wrapper.SETUP,
        "full_setup": f"CostFlow-Full-Setup-{policy['source']['release_version']}.exe",
    }[role]


def contract(policy, manifest):
    check_policy(policy)
    require(
        set(manifest)
        == {
            "schema",
            "source",
            "role",
            "files",
            "sign_targets",
            "dependency",
            "source_archive",
            "build",
        }
        and manifest["schema"] == "costflow.wrapper_signing_input.v1"
        and gate._same(manifest["source"], policy["source"]),
        "WRAPPER_INPUT_SOURCE",
    )
    name = target(policy, manifest["role"])
    files = gate._declared_inventory(manifest["files"])
    require(
        set(files) == {name} and gate._same(manifest["sign_targets"], [name]),
        "WRAPPER_TARGET_SCOPE",
    )
    wrapper.content(manifest["dependency"])
    wrapper.content(manifest["source_archive"])
    build = manifest["build"]
    require(
        isinstance(build, dict)
        and set(build) == {"run_id", "artifact_id"}
        and all(
            isinstance(x, str) and re.fullmatch(r"[1-9][0-9]{0,19}", x) for x in build.values()
        ),
        "WRAPPER_BUILD",
    )
    return files


def verify_input(policy, manifest, root, archive):
    files = contract(policy, manifest)
    gate._inventory(manifest["files"], root)
    require(wrapper.identity(archive) == manifest["source_archive"], "WRAPPER_SOURCE_ARCHIVE")
    # The owner pins the archive bytes; its comment/workflow are additional
    # readback predicates, not a claim that a JSON document authenticates Git.
    with zipfile.ZipFile(archive) as stream:
        require(
            stream.comment == policy["source"]["commit"].encode("ascii"), "WRAPPER_ARCHIVE_SOURCE"
        )
        names = stream.namelist()
        ci = [name for name in names if name.endswith("/.github/workflows/ci.yml")]
        require(len(names) == len(set(names)) and len(ci) == 1, "WRAPPER_ARCHIVE_CI")
        import hashlib

        entry = stream.getinfo(ci[0])
        require(
            0 < entry.file_size <= gate.MAX_JSON and not entry.flag_bits & 1, "WRAPPER_ARCHIVE_CI"
        )
        require(
            hashlib.sha256(stream.read(entry)).hexdigest() == policy["ci_sha256"], "WRAPPER_OLD_CI"
        )
    return files


def directory(path):
    require(
        path.is_absolute()
        and ".." not in path.parts
        and path.is_dir()
        and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)),
        "WRAPPER_DIRECTORY",
    )


def verify_approval(policy, manifest, approval, approval_sha256, root, context, *, claim=True):
    contract(policy, manifest)
    require(
        approval.get("enabled") is True
        and approval.get("signing_allowed") is True
        and approval.get("key_handoff_approved") is True,
        "WRAPPER_APPROVAL_DISABLED",
    )
    require(
        set(approval)
        == {
            "schema",
            "enabled",
            "signing_allowed",
            "key_handoff_approved",
            "repository",
            "source",
            "role",
            "manifest_sha256",
            "implementation",
            "context",
            "metadata_sha256",
            "verification_tools",
            "signing",
            "custody",
            "replay_root",
            "transport",
        }
        and approval["schema"] == "costflow.wrapper_signing_approval.v1"
        and approval["repository"] == gate.REPOSITORY
        and gate._same(approval["source"], policy["source"])
        and approval["role"] == manifest["role"]
        and gate._hex(approval_sha256),
        "WRAPPER_APPROVAL",
    )
    directory(root)
    require(
        {p.name for p in root.iterdir()}
        == {"unsigned.json", "source.zip", "payload", "dependency", "evidence"},
        "WRAPPER_INTAKE_LAYOUT",
    )
    require(
        gate._same(gate._json(root / "unsigned.json", approval["manifest_sha256"]), manifest),
        "WRAPPER_MANIFEST",
    )
    verify_input(policy, manifest, root / "payload", root / "source.zip")
    require(wrapper.identity(root / "dependency") == manifest["dependency"], "WRAPPER_DEPENDENCY")
    impl = approval["implementation"]
    require(
        isinstance(impl, dict)
        and set(impl) == {"commit", "tree", "code"}
        and gate._hex(impl["commit"], 40)
        and gate._hex(impl["tree"], 40)
        and set(impl["code"]) == CODE
        and all(gate._hex(x) for x in impl["code"].values()),
        "WRAPPER_IMPLEMENTATION",
    )
    require(
        set(context)
        == {
            "repository",
            "event",
            "actor",
            "triggering_actor",
            "attempt",
            "workflow_sha",
            "approved_workflow_sha",
            "ref",
            "implementation",
        }
        and gate._same(context, approval["context"])
        and context["repository"] == gate.REPOSITORY
        and context["event"] == "workflow_dispatch"
        and context["actor"] == context["triggering_actor"] == "justintanghx"
        and type(context["attempt"]) is int
        and context["attempt"] == 1
        and context["ref"] == policy["producer"]["ref"]
        and context["workflow_sha"] == context["approved_workflow_sha"] == impl["commit"]
        and context["implementation"] == {k: impl[k] for k in ("commit", "tree")},
        "WRAPPER_CONTEXT",
    )
    for name, digest in impl["code"].items():
        require(gate._sha256(ROOT / name) == digest, "WRAPPER_CODE_DRIFT")
    evidence = root / "evidence"
    directory(evidence)
    require(
        {p.name for p in evidence.iterdir()} == METADATA
        and set(approval["metadata_sha256"]) == METADATA,
        "WRAPPER_METADATA_SCOPE",
    )
    records = {
        name: gate._json(evidence / name, digest)
        for name, digest in approval["metadata_sha256"].items()
    }
    verify_provenance(policy, manifest, records)
    verify_transport(manifest, approval, root, records["artifact.json"])
    tools = approval["verification_tools"]
    require(set(tools) == {"python", "pwsh", "signtool"}, "WRAPPER_TOOL_SCOPE")
    for descriptor in tools.values():
        wrapper.bound(descriptor)
    require(
        gate._same(
            approval["signing"],
            {
                "signtool_path": tools["signtool"]["path"],
                "signtool_sha256": tools["signtool"]["sha256"],
            },
        ),
        "WRAPPER_TOOL_BINDING",
    )
    custody = approval["custody"]
    require(
        set(custody) == {"pfx_bytes", "pfx_sha256"}
        and type(custody["pfx_bytes"]) is int
        and 0 < custody["pfx_bytes"] <= 36864
        and gate._hex(custody["pfx_sha256"]),
        "WRAPPER_CUSTODY_PENDING",
    )
    require(isinstance(approval["replay_root"], str), "WRAPPER_REPLAY_ROOT")
    replay = Path(approval["replay_root"])
    directory(replay)
    # Never delete/recreate this marker on failure. Repeated admission is refused;
    # durable history + latest selection are separately checked below.
    marker = replay / f"wrapper-{manifest['build']['artifact_id']}-{manifest['role']}.claim"
    if claim is None:
        # Public preflight for the live controller. Only the existing native
        # owner may create the durable claim immediately before private capture.
        require(not marker.exists() and not marker.is_symlink(), "WRAPPER_REPLAY")
        return
    if claim:
        try:
            with marker.open("xb") as stream:
                stream.write(approval_sha256.encode("ascii"))
        except FileExistsError:
            require(False, "WRAPPER_REPLAY")
    else:
        gate._ordinary(marker)
        require(marker.read_bytes() == approval_sha256.encode("ascii"), "WRAPPER_CLAIM")


def verify_transport(manifest, approval, root, artifact):
    transport = wrapper.bound(approval["transport"])
    require(
        wrapper.identity(transport) == {"bytes": artifact["bytes"], "sha256": artifact["sha256"]}
        and artifact["bytes"] <= 249561088,
        "WRAPPER_ORIGINAL_ARTIFACT",
    )
    paths = {"unsigned.json", "source.zip", "dependency", "payload/" + manifest["sign_targets"][0]}
    with zipfile.ZipFile(transport) as stream:
        names = stream.namelist()
        require(len(names) == len(paths) and set(names) == paths, "WRAPPER_TRANSPORT_SCOPE")
        require(
            sum(entry.file_size for entry in stream.infolist()) <= 1073741824,
            "WRAPPER_TRANSPORT_CAP",
        )
        import hashlib

        for name in names:
            entry = stream.getinfo(name)
            expected = wrapper.identity(root / name)
            require(
                not entry.flag_bits & 1 and entry.file_size == expected["bytes"],
                "WRAPPER_TRANSPORT_BYTES",
            )
            digest = hashlib.sha256()
            with stream.open(entry) as incoming:
                while block := incoming.read(1024 * 1024):
                    digest.update(block)
            require(digest.hexdigest() == expected["sha256"], "WRAPPER_TRANSPORT_BYTES")


def verify_provenance(policy, manifest, records):
    run, artifact, ci, history, jobs = (
        records[name]
        for name in ("run.json", "artifact.json", "ci.json", "history.json", "jobs.json")
    )
    producer = policy["producer"]
    expected_run = {
        "id": manifest["build"]["run_id"],
        "attempt": 1,
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "repository": gate.REPOSITORY,
        "actor": "justintanghx",
        "triggering_actor": "justintanghx",
        "source": policy["source"],
        "producer": producer,
    }
    require(gate._same(run, expected_run), "WRAPPER_PRODUCER_RUN")
    require(
        set(artifact) == {"id", "run_id", "attempt", "name", "expired", "bytes", "sha256"}
        and artifact["id"] == manifest["build"]["artifact_id"]
        and artifact["run_id"] == run["id"]
        and type(artifact["attempt"]) is int
        and artifact["attempt"] == 1
        and artifact["name"] == f"costflow-wrapper-unsigned-{manifest['role']}-{run['id']}-attempt1"
        and artifact["expired"] is False
        and type(artifact["bytes"]) is int
        and 0 < artifact["bytes"] <= gate.MAX_BYTES
        and gate._hex(artifact["sha256"]),
        "WRAPPER_ARTIFACT",
    )
    require(
        set(ci)
        == {
            "id",
            "attempt",
            "repository",
            "actor",
            "triggering_actor",
            "event",
            "source",
            "workflow_sha256",
            "status",
            "conclusion",
        }
        and isinstance(ci["id"], str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", ci["id"])
        and type(ci["attempt"]) is int
        and ci["attempt"] == 1
        and ci["repository"] == gate.REPOSITORY
        and ci["actor"] == ci["triggering_actor"] == "justintanghx"
        and ci["event"] in {"push", "pull_request"}
        and gate._same(ci["source"], policy["source"])
        and ci["workflow_sha256"] == policy["ci_sha256"]
        and ci["status"] == "completed"
        and ci["conclusion"] == "success",
        "WRAPPER_CI",
    )
    require(
        set(jobs) == {"run_id", "attempt", "jobs"}
        and jobs["run_id"] == ci["id"]
        and type(jobs["attempt"]) is int
        and jobs["attempt"] == 1
        and gate._same(
            jobs["jobs"], {name: {"status": "completed", "conclusion": "success"} for name in JOBS}
        ),
        "WRAPPER_SIX_JOBS",
    )
    require(
        set(history)
        == {"source", "latest_producer_run_id", "latest_ci_run_id", "signed_artifacts", "complete"}
        and gate._same(history["source"], policy["source"])
        and history["latest_producer_run_id"] == run["id"]
        and history["latest_ci_run_id"] == ci["id"]
        and history["complete"] is True
        and isinstance(history["signed_artifacts"], list)
        and manifest["build"]["artifact_id"] not in history["signed_artifacts"],
        "WRAPPER_HISTORY_OR_REPLAY",
    )


def verify_readback(policy, receipt, root, unsigned, unsigned_sha256):
    contract(policy, unsigned)
    require(
        set(receipt) == {"schema", "source", "unsigned_manifest_sha256", "files", "signatures"}
        and receipt["schema"] == "costflow.cloud_signing_readback.v1"
        and gate._same(receipt["source"], policy["source"])
        and receipt["unsigned_manifest_sha256"] == unsigned_sha256,
        "WRAPPER_READBACK",
    )
    files = gate._inventory(receipt["files"], root)
    require(set(files) == set(unsigned["sign_targets"]), "WRAPPER_READBACK_SCOPE")
    gate.verify_signature_records(receipt["signatures"], files, set(unsigned["sign_targets"]))


def export_result(
    policy, manifest, approval, approval_sha256, intake, context, output, destination
):
    """Convert observed native output only after strict checks and real PE verification."""
    verify_approval(policy, manifest, approval, approval_sha256, intake, context, claim=False)
    directory(output)
    require(
        {p.name for p in output.iterdir()}
        == {"context.json", "payload", "readback.json", "result.json"},
        "WRAPPER_OUTPUT_SCOPE",
    )
    require(
        gate._same(
            gate._json(output / "context.json", gate._sha256(output / "context.json")), context
        ),
        "WRAPPER_OUTPUT_CONTEXT",
    )
    # Exclusive terminal consumption; failed verification cannot be retried into
    # success or replayed with a different destination from the same artifact.
    terminal = (
        Path(approval["replay_root"])
        / f"wrapper-{manifest['build']['artifact_id']}-{manifest['role']}.export"
    )
    try:
        with terminal.open("xb") as stream:
            stream.write(approval_sha256.encode("ascii"))
    except FileExistsError:
        require(False, "WRAPPER_RESULT_REPLAY")
    unsigned_sha = approval["manifest_sha256"]
    readback_sha = gate._sha256(output / "readback.json")
    readback = gate._json(output / "readback.json", readback_sha)
    native_sha = gate._sha256(output / "result.json")
    native = gate._json(output / "result.json", native_sha)
    verify_readback(policy, readback, output / "payload", manifest, unsigned_sha)
    gate.verify_publication_result(
        policy, manifest, unsigned_sha, native, approval_sha256, readback_sha
    )
    name, role = target(policy, manifest["role"]), manifest["role"]
    signed = output / "payload" / name
    before = wrapper.identity(signed)
    wrapper.verify_signed_image(intake / "payload" / name, signed)
    plan = {
        "version": policy["source"]["release_version"],
        "verification_tools": {
            key: approval["verification_tools"][key] for key in ("pwsh", "signtool")
        },
    }
    diagnostics = {}
    wrapper.verify_signature(
        signed, role, plan, deadline=time.monotonic() + 180, owned=True, diagnostics=diagnostics
    )
    require(diagnostics.get("tree_cleanup_complete") is True, "WRAPPER_VERIFIER_CLEANUP")
    require(wrapper.identity(signed) == before, "WRAPPER_SIGNED_BYTE_DRIFT")
    # Recheck every public input after native verification; never emit a receipt
    # based solely on asserted success/cleanup JSON or constants from fixtures.
    verify_approval(policy, manifest, approval, approval_sha256, intake, context, claim=False)
    require(
        gate._sha256(output / "readback.json") == readback_sha
        and gate._sha256(output / "result.json") == native_sha,
        "WRAPPER_RESULT_DRIFT",
    )
    require(
        {p.name for p in output.iterdir()}
        == {"context.json", "payload", "readback.json", "result.json"}
        and gate._same(
            gate._json(output / "context.json", gate._sha256(output / "context.json")), context
        ),
        "WRAPPER_OUTPUT_DRIFT",
    )
    verify_readback(policy, readback, output / "payload", manifest, unsigned_sha)
    result = {
        "schema": "costflow.wrapper_signed_result.v1",
        "source": policy["source"],
        "role": role,
        "unsigned": {key: manifest["files"][0][key] for key in ("bytes", "sha256")},
        "signed": before,
        "dependency": manifest["dependency"],
        "cleanup": native["cleanup"],
        "native_codes": native["native_codes"],
        "succeeded": True,
        "release_qualified": False,
        "promotion_allowed": False,
    }
    require(destination.is_absolute() and ".." not in destination.parts, "WRAPPER_RECEIPT_PATH")
    directory(destination.parent)
    wrapper.write_json(destination, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("input", "approval", "readback", "cms", "export"))
    for name in (
        "policy",
        "manifest",
        "artifact-root",
        "source-archive",
        "approval",
        "context",
        "run",
        "artifact",
        "unsigned-manifest",
        "output",
        "receipt",
    ):
        parser.add_argument("--" + name, type=Path)
    for name in ("policy-sha256", "manifest-sha256", "approval-sha256", "unsigned-manifest-sha256"):
        parser.add_argument("--" + name)
    args = parser.parse_args(argv)
    try:
        if args.mode == "cms":
            from scripts.cloud_windows_signature import _cms_payload

            gate._ordinary(args.artifact_root)
            print(base64.b64encode(_cms_payload(args.artifact_root)).decode("ascii"))
            return 0
        policy = gate._json(args.policy, args.policy_sha256)
        check_policy(policy)
        manifest = gate._json(args.manifest, args.manifest_sha256)
        if args.mode == "input":
            verify_input(policy, manifest, args.artifact_root, args.source_archive)
        elif args.mode == "readback":
            unsigned = gate._json(args.unsigned_manifest, args.unsigned_manifest_sha256)
            verify_readback(
                policy, manifest, args.artifact_root, unsigned, args.unsigned_manifest_sha256
            )
        else:
            approval = gate._json(args.approval, args.approval_sha256)
            context = gate._json(args.context, gate._sha256(args.context))
            if args.mode == "approval":
                verify_approval(
                    policy, manifest, approval, args.approval_sha256, args.artifact_root, context
                )
            else:
                export_result(
                    policy,
                    manifest,
                    approval,
                    args.approval_sha256,
                    args.artifact_root,
                    context,
                    args.output,
                    args.receipt,
                )
        print(
            json.dumps(
                {
                    "consistent": True,
                    "provenance_authenticated": False,
                    "release_qualified": False,
                    "promotion_allowed": False,
                }
            )
        )
        return 0
    except (
        gate.PreparationError,
        ValueError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        zipfile.BadZipFile,
    ) as error:
        print(
            json.dumps(
                {
                    "reason_code": getattr(error, "code", "WRAPPER_CONTRACT_REJECTED"),
                    "succeeded": False,
                    "release_qualified": False,
                    "promotion_allowed": False,
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

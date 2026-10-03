"""Prepare an owner-local, public-only signer launch; never upload or dispatch."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import release_signing_preflight as gate
from scripts.cloud_signing_trust import INTERNAL_MODE, check_root_receipt

BOOTSTRAP = "6896550fc696b6c18fe79f9dafa8c51c4a973396"
DESTINATION = gate.SIGNING_REPOSITORY
REF = "refs/heads/cloud/signing-owner-activation"
PUBLIC_PATHS = {
    ".gitattributes",
    "README.md",
    ".github/workflows/cloud-signing-prepared.yml",
    "scripts/cloud_signing_policy.json",
    "scripts/cloud_signing_approval.json",
    "scripts/public/costflow_ca.cer",
}
MAX_BUNDLE_BYTES = 1024 * 1024
AUTHOR = {"name": "justintanghx", "email": "278867284+justintanghx@users.noreply.github.com"}


def git_sha(kind: str, raw: bytes) -> str:
    return hashlib.sha1(kind.encode() + b" " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def tree_sha(files: dict[str, bytes]) -> str:
    entries = {}
    for path, raw in files.items():
        part, separator, rest = path.partition("/")
        if separator:
            entries.setdefault(part, {})[rest] = raw
        else:
            entries[part] = raw
    raw = bytearray()
    for name, value in sorted(
        entries.items(), key=lambda row: row[0] + ("/" if isinstance(row[1], dict) else "")
    ):
        folder = isinstance(value, dict)
        sha = tree_sha(value) if folder else git_sha("blob", value)
        raw.extend(
            ("40000" if folder else "100644").encode()
            + b" "
            + name.encode("utf-8")
            + b"\0"
            + bytes.fromhex(sha)
        )
    return git_sha("tree", bytes(raw))


def commit_record(files: dict[str, bytes], parent: str, message: str, at: str) -> dict:
    gate._require(
        set(files) == PUBLIC_PATHS and gate._hex(parent, 40),
        "Exact public static signer inventory required",
    )
    gate._require(
        message
        in {
            "Register reviewed disabled CostFlow signer",
            "Activate exact owner-approved CostFlow signing batch",
        },
        "Fixed public commit message required",
    )
    time = datetime.fromisoformat(at.replace("Z", "+00:00"))
    gate._require(
        time.tzinfo is not None and time.utcoffset().total_seconds() == 0 and time.microsecond == 0,
        "Whole-second UTC public commit time required",
    )
    stamp = str(int(time.timestamp())) + " +0000"
    actor = AUTHOR["name"] + " <" + AUTHOR["email"] + "> " + stamp
    tree = tree_sha(files)
    raw = f"tree {tree}\nparent {parent}\nauthor {actor}\ncommitter {actor}\n\n{message}\n".encode()
    author = {**AUTHOR, "date": time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return {
        "sha": git_sha("commit", raw),
        "tree": tree,
        "parent": parent,
        "message": message,
        "author": author,
        "committer": author,
        "files": [
            {
                "path": path,
                "mode": "100644",
                "type": "blob",
                "sha": git_sha("blob", content),
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "content_base64": base64.b64encode(content).decode("ascii"),
            }
            for path, content in sorted(files.items())
        ],
    }


def verify_implementation(root: Path, implementation: dict, policy_path: Path) -> None:
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL)

    gate._require(
        git("rev-parse", "HEAD").decode().strip() == implementation["commit"]
        and git("rev-parse", "HEAD^{tree}").decode().strip() == implementation["tree"]
        and not git("status", "--porcelain"),
        "Exact clean frozen implementation required",
    )
    gate._require(
        git("show", "HEAD:scripts/cloud_signing_policy.json") == policy_path.read_bytes(),
        "Implementation must contain these exact policy bytes",
    )


def verify_root_rehearsal(directory: Path, approval: dict) -> None:
    """Reject empty/cancelled/unrelated Root evidence before a launch is sealable."""

    def record(name):
        path = directory / name
        return gate._json(path, gate._sha256(path))

    root_approval = record("approval.json")
    run, artifact = record("run.json"), record("artifact.json")
    gate._require(
        root_approval["enabled"] is True
        and root_approval["schema"] == "costflow.current_user_root_rehearsal_approval.v1"
        and root_approval["repository"] == gate.REPOSITORY
        and root_approval["implementation"] == approval["implementation"],
        "Native Root rehearsal must bind this exact implementation",
    )
    gate._require(
        run["status"] == "completed"
        and run["conclusion"] == "success"
        and type(run["run_attempt"]) is int
        and run["run_attempt"] == 1
        and run["event"] == "push"
        and run["repository"]["full_name"] == gate.REPOSITORY
        and run["actor"]["login"] == run["triggering_actor"]["login"] == "justintanghx"
        and run["path"] == ".github/workflows/cloud-signing-root-rehearsal.yml"
        and gate._hex(run["head_sha"], 40),
        "Successful one-attempt native Root run required",
    )
    archive = directory / "result.zip"
    gate._ordinary(archive)
    gate._require(
        0 < archive.stat().st_size <= 131072
        and artifact["expired"] is False
        and artifact["name"] == "costflow-public-root-result"
        and artifact["size_in_bytes"] == archive.stat().st_size
        and artifact["digest"] == "sha256:" + gate._sha256(archive)
        and artifact["workflow_run"]["id"] == run["id"]
        and artifact["workflow_run"]["head_sha"] == run["head_sha"]
        and artifact["workflow_run"]["head_branch"] == run["head_branch"],
        "Exact downloaded native Root artifact required",
    )
    with zipfile.ZipFile(archive) as zip_file:
        members = zip_file.infolist()
        gate._require(
            len(members) == 1
            and members[0].filename == "costflow-root-rehearsal.json"
            and not members[0].is_dir()
            and 0 < members[0].file_size <= 16384
            and members[0].compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            and not members[0].flag_bits & 1
            and (members[0].external_attr >> 16) & 0o170000 in {0, 0o100000},
            "One bounded ordinary Root receipt required",
        )
        raw = zip_file.read(members[0])
    gate._require(
        hashlib.sha256(raw).hexdigest() == approval["signing"]["trust"]["native_rehearsal_sha256"],
        "Owner-selected native Root receipt differs",
    )
    check_root_receipt(json.loads(raw), gate._sha256(directory / "approval.json"), mode="Rehearse")


def make_bundle(
    root: Path,
    policy_path: Path,
    approval_path: Path,
    input_root: Path,
    run_path: Path,
    artifact_path: Path,
    root_evidence: Path,
    timestamp: str,
) -> dict:
    """Seal only an eligible existing source artifact and reviewed custody record."""
    policy = gate._json(policy_path, gate._sha256(policy_path))
    approval_hash = gate._sha256(approval_path)
    approval = gate._json(approval_path, approval_hash)
    verify_implementation(root, approval["implementation"], policy_path)
    gate._require(
        approval["signing"]["trust"]["mode"] == INTERNAL_MODE,
        "Reviewed internal test mode required; no public revocation/reputation claim",
    )
    verify_root_rehearsal(root_evidence, approval)
    unsigned_path = input_root / "unsigned.json"
    unsigned = gate._json(unsigned_path, approval["unsigned_manifest_sha256"])
    gate._require(
        approval["custody"]["pfx_sha256"]
        == "1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69"
        and approval["custody"]["pfx_bytes"] == 4540,
        "Approved stored owner PFX identity required",
    )
    gate._require(
        approval["policy_sha256"] == gate._sha256(policy_path), "Exact policy bytes required"
    )
    run = gate._json(run_path, gate._sha256(run_path))
    artifact = gate._json(artifact_path, gate._sha256(artifact_path))
    gate.verify_intake(policy, unsigned, input_root, approval["build"], run, artifact)
    template = (root / ".github/workflows/cloud-signing-prepared.yml").read_text(encoding="utf-8")
    gate._require(
        template.count("false && github.repository") == 1, "Disabled trusted workflow required"
    )
    frozen = {
        "FROZEN_IMPLEMENTATION_SHA": approval["implementation"]["commit"],
        "FROZEN_IMPLEMENTATION_TREE": approval["implementation"]["tree"],
        "FROZEN_POLICY_SHA256": approval["policy_sha256"],
        "FROZEN_APPROVAL_SHA256": approval_hash,
        "FROZEN_UNSIGNED_MANIFEST_SHA256": approval["unsigned_manifest_sha256"],
        "FROZEN_BUILD_RUN_ID": approval["build"]["run_id"],
        "FROZEN_INPUT_ARTIFACT_ID": approval["build"]["artifact_id"],
    }
    for name, value in frozen.items():
        token = name + ": ''"
        gate._require(template.count(token) == 1, "Unmodified trusted activation template required")
        template = template.replace(token, name + ": '" + value + "'")
    public_root = (root / "scripts/public/costflow_ca.cer").read_bytes()
    gate._require(
        hashlib.sha256(public_root).hexdigest() == gate.SIGNER["root_sha256"],
        "Existing exact public CA required",
    )
    attributes = b"/README.md text eol=lf\n/.github/workflows/cloud-signing-prepared.yml text eol=lf\n/scripts/cloud_signing_policy.json text eol=lf\n/scripts/cloud_signing_approval.json text eol=lf\n/scripts/public/*.cer -text\n"
    readme = b"# CostFlow owner signing custody\n\nPrivate owner-only static signer. Codex/Supabase remain excluded.\nOnly the reviewed owner activation ref and exact dispatch SHA may sign an eligible immutable artifact.\nNo source artifact supplies executable signing code. PFX secrets occur only in the signing step.\nNo release, production or LocalMachine trust is authorized.\nRemove the three batch secrets and revoke the source-read token after acceptance.\n"
    active_files = {
        ".gitattributes": attributes,
        "README.md": readme,
        ".github/workflows/cloud-signing-prepared.yml": template.replace(
            "false && github.repository", "github.repository", 1
        ).encode(),
        "scripts/cloud_signing_policy.json": policy_path.read_bytes(),
        "scripts/cloud_signing_approval.json": approval_path.read_bytes(),
        "scripts/public/costflow_ca.cer": public_root,
    }
    registration_approval = {**approval, "enabled": False}
    registration_bytes = (json.dumps(registration_approval, indent=2) + "\n").encode()
    registration_files = {
        **active_files,
        ".github/workflows/cloud-signing-prepared.yml": template.replace(
            "FROZEN_APPROVAL_SHA256: '" + approval_hash + "'",
            "FROZEN_APPROVAL_SHA256: '" + hashlib.sha256(registration_bytes).hexdigest() + "'",
        ).encode(),
        "scripts/cloud_signing_approval.json": registration_bytes,
    }
    registration = commit_record(
        registration_files, BOOTSTRAP, "Register reviewed disabled CostFlow signer", timestamp
    )
    activation = commit_record(
        active_files,
        registration["sha"],
        "Activate exact owner-approved CostFlow signing batch",
        timestamp,
    )
    context = {
        "repository": DESTINATION,
        "event": "workflow_dispatch",
        "actor": "justintanghx",
        "triggering_actor": "justintanghx",
        "attempt": 1,
        "workflow_sha": activation["sha"],
        "approved_workflow_sha": activation["sha"],
        "ref": REF,
        "implementation": approval["implementation"],
    }
    gate.verify_approval(policy, unsigned, approval, input_root, context, run, artifact)
    bundle = {
        "schema": "costflow.owner_signer_public_launch.v1",
        "repository": DESTINATION,
        "expected_bootstrap": BOOTSTRAP,
        "owner": "justintanghx",
        "activation_ref": REF,
        "workflow_path": ".github/workflows/cloud-signing-prepared.yml",
        "registration": registration,
        "activation": activation,
        "approval_sha256": approval_hash,
        "policy_sha256": approval["policy_sha256"],
        "source": approval["source"],
        "implementation": approval["implementation"],
        "build": approval["build"],
        "private_material_present": False,
        "release_allowed": False,
        "production_allowed": False,
        "requires_owner_cached_cli": True,
        "requires_exact_parent_review": True,
        "automatic_retry": False,
    }
    gate._require(len(encode_bundle(bundle)) <= MAX_BUNDLE_BYTES, "Bounded public launch required")
    return bundle


def encode_bundle(bundle: dict) -> bytes:
    return (json.dumps(bundle, indent=2) + "\n").encode()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "approval", "input-root", "run", "artifact", "root-evidence", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--commit-time-utc", required=True)
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        bundle = make_bundle(
            root,
            args.policy,
            args.approval,
            args.input_root,
            args.run,
            args.artifact,
            args.root_evidence,
            args.commit_time_utc,
        )
        raw = encode_bundle(bundle)
        with args.output.open("xb") as stream:
            stream.write(raw)
        print(
            json.dumps(
                {
                    "ready": True,
                    "bundle_sha256": hashlib.sha256(raw).hexdigest(),
                    "registration_sha": bundle["registration"]["sha"],
                    "activation_sha": bundle["activation"]["sha"],
                    "private_material_present": False,
                    "published": False,
                    "workflow_started": False,
                }
            )
        )
        return 0
    except Exception:
        print('{"ready":false,"published":false,"workflow_started":false}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

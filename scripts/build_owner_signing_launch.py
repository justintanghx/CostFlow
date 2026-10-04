"""Prepare an owner-local, public-only signer launch; never upload or dispatch."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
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

ROOT_V7_IMPLEMENTATION = {"commit": "308e01f9fc38ce9d7d9c5716a96ab825b6eee562",
                          "tree": "736d54b0a0808aa691d7b6f844d1b830ec6ec6ff"}
ROOT_V7_CORE = {
    "scripts/CostFlowCurrentUserRoot.cs": "afcab80085ebffbaf316b05becb7179072ab761c59737a5af03d19fce050b0c9",
    "scripts/CostFlowPublicRootObserver.cs": "aa2f6547253a2c77e0497b4fe18818302fc7c3a434e2221810ccd1ab5bc10f2b",
    "scripts/CostFlowPublicRootConfirmation.cs": "a944fdd21bfa27a11e6c47655e150041812ad218ee7a60c0393c56b06a455c63",
}
ROOT_V7_DECISIONS_SHA256 = "e3cc42a6b8ebcc02adafc1dda56c52f4c104eccd76acdf2eebc8a3059c1a709d"


def verify_reused_root_components(root: Path, implementation: dict) -> None:
    """Reuse v7 normal native path only while its native/decision bytes remain exact."""
    gate._require(implementation == ROOT_V7_IMPLEMENTATION,
                  "Only the independently accepted v7 component reuse is supported")
    for name, digest in ROOT_V7_CORE.items():
        gate._require(gate._sha256(root / name) == digest,
                      "Rehearsed native Root component changed")
    decisions = (root / "scripts/PublicRootConfirmation.ps1").read_bytes().split(
        b"function Get-PublicRootConfirmationDecision", 1)
    gate._require(len(decisions) == 2 and hashlib.sha256(decisions[1]).hexdigest() == ROOT_V7_DECISIONS_SHA256,
                  "Rehearsed Root decision and reservation functions changed")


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


def verify_root_rehearsal(directory: Path, approval: dict, root: Path | None = None) -> None:
    """Reject empty/cancelled/unrelated Root evidence before a launch is sealable."""

    def record(name):
        path = directory / name
        return gate._json(path, gate._sha256(path))

    root_approval = record("approval.json")
    run, artifact = record("run.json"), record("artifact.json")
    gate._require(
        root_approval["enabled"] is True
        and root_approval["schema"] == "costflow.current_user_root_rehearsal_approval.v1"
        and root_approval["repository"] == gate.REPOSITORY,
        "Enabled source-repository native Root evidence required",
    )
    reused = root_approval["implementation"] != approval["implementation"]
    if reused:
        gate._require(root is not None, "Native Root rehearsal must bind this exact implementation")
        verify_reused_root_components(root, root_approval["implementation"])
        gate._require(gate._sha256(directory / "approval.json") == "08a1bdd1be3cee9ebb956d9d4e7b08945a154bfc45a9332dd62d5a72cda93604"
                      and run["id"] == 37167446084
                      and run["head_sha"] == "a3af2abe1f4705fc3b4d93591d7c1add34b6be18"
                      and artifact["digest"] == "sha256:a146b31af314a6aaa81e33fe7efc249539087839bc5ddf9797ff9737cbebaa4e"
                      and approval["signing"]["trust"]["native_rehearsal_sha256"] == "fb232d85863ff1bbdc0e9560c4dafd63d9f72e258522920fd506a04aac9ccb4d",
                      "Exact independently reopened v7 artifact/approval/receipt reuse required")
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
    def ordinary_member(info, cap):
        gate._require(
            not info.is_dir() and 0 < info.file_size <= cap
            and info.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            and not info.flag_bits & 1
            and (info.external_attr >> 16) & 0o170000 in {0, 0o100000},
            "Bounded ordinary native Root evidence required",
        )

    with zipfile.ZipFile(archive) as zip_file:
        members = zip_file.infolist()
        gate._require(len(members) == 1, "One native Root artifact member required")
        item = members[0]
        if item.filename == "costflow-root-rehearsal.json":
            ordinary_member(item, 16384)
            raw = zip_file.read(item)
        else:
            gate._require(item.filename == "evidence.zip", "Exact native Root evidence ZIP required")
            ordinary_member(item, 131072)
            with zipfile.ZipFile(io.BytesIO(zip_file.read(item))) as evidence:
                caps = {"costflow-root-rehearsal.json": 8192, "supervisor.json": 4096,
                        "observation.json": 32768, "dialog-add.png": 32768,
                        "dialog-delete.png": 32768}
                rows = evidence.infolist()
                names = {row.filename for row in rows}
                gate._require(len(names) == len(rows) and names <= set(caps)
                              and {"costflow-root-rehearsal.json", "supervisor.json", "observation.json"} <= names
                              and sum(row.file_size for row in rows) <= 131072,
                              "Exact bounded public Root diagnostic inventory required")
                contents = {}
                for row in rows:
                    ordinary_member(row, caps[row.filename])
                    contents[row.filename] = evidence.read(row)
                raw = contents["costflow-root-rehearsal.json"]
                supervisor = json.loads(contents["supervisor.json"])
                observed = json.loads(contents["observation.json"])
                gate._require(supervisor["schema"] == "costflow.public_root_supervisor_result.v1"
                              and supervisor["cleanup_qualified"] is True
                              and supervisor["wrapper_exit_code"] == supervisor["actual_importer_exit_code"] == supervisor["observer_exit_code"] == 0
                              and supervisor["importer"]["timed_out"] is False
                              and supervisor["importer"]["kill_issued"] is False
                              and supervisor["importer"]["stage"] == "close store returned"
                              and observed["schema"] == "costflow.public_root_ui_observation.v3"
                              and observed["completed"] is True
                              and observed["confirmation_blocked"] is False
                              and "observer_failed" not in observed,
                              "Native child and public observer terminal evidence required")
                introduced = json.loads(raw)["created"] is True
                confirmations = observed["confirmations"]
                gate._require([row["operation"] for row in confirmations] == (["add", "delete"] if introduced else [])
                              and len(confirmations) == supervisor["confirmation_count"],
                              "Exact once-per-operation native Root confirmations required")
                for row in confirmations:
                    gate._require(row["attempt_reserved"] is True and row["message_attempted"] is True
                                  and row["message_completed"] is True and row["native_error"] == 0
                                  and row["native_reason"] == "targeted_message_completed"
                                  and row["decision"]["allowed"] is True
                                  and len(row["decision"]["predicates"]) == 18
                                  and all(value is True for value in row["decision"]["predicates"].values()),
                                  "Complete fresh native Root confirmation proof required")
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
    verify_root_rehearsal(root_evidence, approval, root)
    gate._require(approval.get("confirmation", {}).get("approved") is True,
                  "Reviewed public Root confirmation required for the bounded signing path")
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


def write_owner_entry(bundle: dict, bundle_path: Path, output: Path) -> None:
    """One pinned owner entry; default is the existing offline Check."""
    gate._require(bundle['schema'] == 'costflow.owner_internal_signer_public_launch.v1'
                  and bundle_path.name == 'owner-launch.json', "Exact internal owner entry required")
    helper = Path(__file__).resolve().parent / 'owner/Publish-CostFlowSigningLaunch.ps1'
    raw = f'''# Public frozen bundle only. Team approval is required before -Execute.
[CmdletBinding()]
param([switch]$Execute)
$ErrorActionPreference = 'Stop'
$helper = Join-Path $PSScriptRoot 'Publish-CostFlowSigningLaunch.ps1'
$bundle = Join-Path $PSScriptRoot 'owner-launch.json'
if ((Get-FileHash -LiteralPath $helper -Algorithm SHA256).Hash.ToLowerInvariant() -cne '{gate._sha256(helper)}') {{ throw 'Frozen owner helper changed' }}
$mode = 'Check'
if ($Execute) {{ $mode = 'PublishAndDispatch' }}
$global:LASTEXITCODE = 0
& $helper -Mode $mode -Bundle $bundle `
  -ApprovedBundleSha256 '{gate._sha256(bundle_path)}' `
  -ApprovedWorkflowSha '{bundle['activation']['sha']}'
exit $LASTEXITCODE
'''.encode()
    with output.open('xb') as stream:
        stream.write(raw)


def make_internal_bundle(root: Path, policy_path: Path, approval_path: Path, timestamp: str,
                         *, execution_ready: bool = False) -> dict:
    """Seal v5 public native descriptors offline; original ZIP is reconstructed only on runner."""
    from scripts import cloud_internal_signing as internal
    policy = gate._json(policy_path, gate._sha256(policy_path))
    approval = gate._json(approval_path, gate._sha256(approval_path))
    gate._require(gate._sha256(policy_path) == approval["policy_sha256"], "Exact internal policy bytes required")
    verify_implementation(root, approval["implementation"], policy_path)
    verify_reused_root_components(root, ROOT_V7_IMPLEMENTATION)
    root_receipt_path = root / "docs/signing-owner-approval/run-37167446084.receipt.json"
    root_receipt = gate._json(root_receipt_path, approval["signing"]["trust"]["native_rehearsal_sha256"])
    check_root_receipt(root_receipt, "08a1bdd1be3cee9ebb956d9d4e7b08945a154bfc45a9332dd62d5a72cda93604", mode="Rehearse")
    expected_owner = subprocess.check_output(["git", "-C", str(root), "show",
        "0c155cba62b6c969de62f313dcca9dd62fbe34ae:scripts/Invoke-PreparedSigning.ps1"])
    current_owner = (root / "scripts/Invoke-PreparedSigning.ps1").read_bytes()
    def native(raw):
        return raw.split(b"$namedKeyCode = @'", 1)[1].split(b"\n'@", 1)[0]
    gate._require(native(expected_owner) == native(current_owner), "Qualified ownership native body differs")
    template = (root / ".github/workflows/cloud-signing-prepared.yml").read_text()
    gate._require(template.count("false && github.repository") == 1, "Disabled trusted template required")
    manifest_hash = approval["internal_manifest_sha256"]
    observed = internal.native_receipt(root)["input"]
    build = {"run_id": str(observed["producer"]["run_id"]), "artifact_id": str(observed["artifact"]["id"]),
             "workflow_commit": observed["producer"]["workflow_commit"], "workflow_path": observed["producer"]["workflow_path"]}
    approval_raw = approval_path.read_bytes()
    gate._require(len(approval_raw) <= 8192, "Bounded public Root approval required")
    approval_hash = hashlib.sha256(approval_raw).hexdigest()
    for name, value in {"FROZEN_IMPLEMENTATION_SHA": approval["implementation"]["commit"],
                        "FROZEN_IMPLEMENTATION_TREE": approval["implementation"]["tree"],
                        "FROZEN_POLICY_SHA256": approval["policy_sha256"], "FROZEN_APPROVAL_SHA256": approval_hash,
                        "FROZEN_UNSIGNED_MANIFEST_SHA256": manifest_hash,
                        "FROZEN_BUILD_RUN_ID": build["run_id"], "FROZEN_INPUT_ARTIFACT_ID": build["artifact_id"]}.items():
        token = name + ": ''"
        gate._require(template.count(token) == 1, "Exact immutable activation slots required")
        template = template.replace(token, name + ": '" + value + "'")
    public_root = (root / "scripts/public/costflow_ca.cer").read_bytes()
    gate._require(hashlib.sha256(public_root).hexdigest() == gate.SIGNER["root_sha256"], "Exact public root required")
    files = {".gitattributes": b"/.gitattributes text eol=lf\n/README.md text eol=lf\n/.github/workflows/cloud-signing-prepared.yml text eol=lf\n/scripts/cloud_signing_policy.json text eol=lf\n/scripts/cloud_signing_approval.json text eol=lf\n/scripts/public/*.cer -text\n",
             "README.md": b"# CostFlow internal test signer\n\nOwner-only existing custody; one exact manual batch, no retry. Reconstruct the same native-inspected original package before Secrets. No source build, product release, installer execution or machine trust. Remove the three batch Secrets and revoke the source-read token after acceptance.\n",
             ".github/workflows/cloud-signing-prepared.yml": template.replace("false && github.repository", "github.repository", 1).encode() if execution_ready else template.encode(),
             "scripts/cloud_signing_policy.json": policy_path.read_bytes(),
             "scripts/cloud_signing_approval.json": approval_raw, "scripts/public/costflow_ca.cer": public_root}
    registration_raw = (json.dumps({**approval, "enabled": False}, indent=2) + "\n").encode()
    registration_files = {**files, "scripts/cloud_signing_approval.json": registration_raw,
        ".github/workflows/cloud-signing-prepared.yml": template.replace(
            "FROZEN_APPROVAL_SHA256: '" + approval_hash + "'", "FROZEN_APPROVAL_SHA256: '" + hashlib.sha256(registration_raw).hexdigest() + "'").encode()}
    registration = commit_record(registration_files, BOOTSTRAP, "Register reviewed disabled CostFlow signer", timestamp)
    activation = commit_record(files, registration["sha"], "Activate exact owner-approved CostFlow signing batch", timestamp)
    context = {"repository": DESTINATION, "event": "workflow_dispatch", "actor": "justintanghx", "triggering_actor": "justintanghx",
               "attempt": 1, "workflow_sha": activation["sha"], "approved_workflow_sha": activation["sha"],
               "ref": internal.REF, "implementation": approval["implementation"]}
    internal.check_approval(policy, approval, context, executable=execution_ready)
    bundle = {"schema": "costflow.owner_internal_signer_public_launch.v1", "repository": DESTINATION,
              "expected_bootstrap": BOOTSTRAP, "owner": "justintanghx", "activation_ref": internal.REF,
              "workflow_path": ".github/workflows/cloud-signing-prepared.yml", "registration": registration,
              "activation": activation, "approval_sha256": approval_hash, "policy_sha256": approval["policy_sha256"],
              "source": approval["source"], "implementation": approval["implementation"], "build": build,
              "private_material_present": False, "release_allowed": False, "production_allowed": False,
              "requires_owner_cached_cli": True, "requires_exact_parent_review": True, "automatic_retry": False,
              "execution_ready": execution_ready}
    gate._require(len(encode_bundle(bundle)) <= MAX_BUNDLE_BYTES, "Bounded public launch required")
    return bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "approval", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("input-root", "run", "artifact", "root-evidence"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--scope", choices=("product", "internal-test"), default="product")
    parser.add_argument("--execution-ready", action="store_true")
    parser.add_argument("--owner-entry", type=Path)
    parser.add_argument("--commit-time-utc", required=True)
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        bundle = make_internal_bundle(root, args.policy, args.approval, args.commit_time_utc,
                                      execution_ready=args.execution_ready) if args.scope == "internal-test" else make_bundle(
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
        if args.owner_entry is not None:
            write_owner_entry(bundle, args.output, args.owner_entry)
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

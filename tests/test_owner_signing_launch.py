"""Public-only launch hashes and failure ordering; no credential, CI or trust store."""

from __future__ import annotations

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import build_owner_signing_launch as launch
from scripts import release_signing_preflight as gate
from tests.test_cloud_signing_trust import internal_scope, receipt
from tests.test_owner_signing_handoff import run_pwsh
from tests.test_prepared_signing import bundle as bundle

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/owner/Publish-CostFlowSigningLaunch.ps1"


def write(path, value):
    path.write_text(json.dumps(value) + "\n")
    return gate._sha256(path)


@pytest.fixture
def root_evidence(tmp_path):
    directory = tmp_path / "root-evidence"
    directory.mkdir()
    implementation = {"commit": "b" * 40, "tree": "c" * 40}
    approved = {
        "schema": "costflow.current_user_root_rehearsal_approval.v1",
        "enabled": True,
        "repository": gate.REPOSITORY,
        "implementation": implementation,
    }
    approval_hash = write(directory / "approval.json", approved)
    native = receipt()
    native.update(mode="Rehearse", approval_sha256=approval_hash)
    raw = json.dumps(native).encode()
    with zipfile.ZipFile(directory / "result.zip", "w") as archive:
        archive.writestr("costflow-root-rehearsal.json", raw)
    run = {
        "id": 789,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "event": "push",
        "repository": {"full_name": gate.REPOSITORY},
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
        "head_sha": "9" * 40,
        "head_branch": "cloud/signing-root-rehearsal-activation-v1",
        "path": ".github/workflows/cloud-signing-root-rehearsal.yml",
    }
    write(directory / "run.json", run)
    archive = directory / "result.zip"
    write(
        directory / "artifact.json",
        {
            "expired": False,
            "name": "costflow-public-root-result",
            "size_in_bytes": archive.stat().st_size,
            "digest": "sha256:" + gate._sha256(archive),
            "workflow_run": {
                "id": run["id"],
                "head_sha": run["head_sha"],
                "head_branch": run["head_branch"],
            },
        },
    )
    approval = {
        "implementation": implementation,
        "signing": {"trust": {"native_rehearsal_sha256": hashlib.sha256(raw).hexdigest()}},
    }
    return directory, approval


@pytest.mark.parametrize(
    "change",
    [
        "cancelled",
        "retry",
        "foreign_actor",
        "expired",
        "archive_changed",
        "implementation_changed",
        "receipt_empty",
        "receipt_failed",
        "receipt_mode",
        "receipt_cleanup",
    ],
)
def test_launch_cannot_use_failed_empty_or_unrelated_native_root(root_evidence, change):
    directory, approval = root_evidence
    if change in {"cancelled", "retry", "foreign_actor"}:
        path = directory / "run.json"
        value = json.loads(path.read_text())
        if change == "cancelled":
            value["conclusion"] = "cancelled"
        elif change == "retry":
            value["run_attempt"] = 2
        else:
            value["actor"]["login"] = "foreign"
        write(path, value)
    elif change == "expired":
        path = directory / "artifact.json"
        value = json.loads(path.read_text())
        value["expired"] = True
        write(path, value)
    elif change == "archive_changed":
        with (directory / "result.zip").open("ab") as stream:
            stream.write(b"changed")
    elif change == "implementation_changed":
        approval["implementation"]["tree"] = "1" * 40
    else:
        native = receipt()
        native.update(mode="Rehearse", approval_sha256=gate._sha256(directory / "approval.json"))
        if change == "receipt_failed":
            native["passed"] = False
        if change == "receipt_mode":
            native["mode"] = "Sign"
        if change == "receipt_cleanup":
            native["cleanup_confirmed"] = False
        raw = b"" if change == "receipt_empty" else json.dumps(native).encode()
        with zipfile.ZipFile(directory / "result.zip", "w") as archive:
            archive.writestr("costflow-root-rehearsal.json", raw)
        path = directory / "artifact.json"
        value = json.loads(path.read_text())
        value.update(
            size_in_bytes=(directory / "result.zip").stat().st_size,
            digest="sha256:" + gate._sha256(directory / "result.zip"),
        )
        write(path, value)
        approval["signing"]["trust"]["native_rehearsal_sha256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(gate.PreparationError):
        launch.verify_root_rehearsal(directory, approval)


def test_positive_root_consistency_preserves_rehearsal_mode(root_evidence):
    launch.verify_root_rehearsal(*root_evidence)


@pytest.fixture
def public_launch(bundle, root_evidence, monkeypatch):
    policy, manifest, approval, root, _, run, artifact = bundle
    intake = root / "input"
    intake.mkdir()
    for name in ("payload", "source.zip", "evidence"):
        (root / name).rename(intake / name)
    with zipfile.ZipFile(intake / "source.zip", "w") as archive:
        archive.comment = policy["source"]["commit"].encode()
        for name in (
            ".python-version",
            "costflow/__init__.py",
            *policy["recipe_sha256"],
            "requirements/cloud-locks.json",
        ):
            archive.writestr(
                name,
                subprocess.check_output(
                    ["git", "show", policy["source"]["commit"] + ":" + name], cwd=ROOT
                ),
            )
    manifest["source_archive"] = {
        "bytes": (intake / "source.zip").stat().st_size,
        "sha256": gate._sha256(intake / "source.zip"),
    }
    for name, field in (
        ("BUSINESS.json", "release_identity"),
        ("candidate.json", "release_binding"),
    ):
        path = intake / "evidence" / name
        value = json.loads(path.read_text())
        value[field]["source_archive_sha256"] = manifest["source_archive"]["sha256"]
        write(path, value)
        approval["qualification"]["evidence"][name] = {
            "bytes": path.stat().st_size,
            "sha256": gate._sha256(path),
        }
    approval["custody"].update(
        pfx_sha256="1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69",
        pfx_bytes=4540,
    )
    approval["signing"]["trust"] = internal_scope()
    approval["signing"]["trust"]["native_rehearsal_sha256"] = root_evidence[1]["signing"]["trust"][
        "native_rehearsal_sha256"
    ]
    policy_path, approval_path = root / "policy.json", root / "approval.json"
    approval["policy_sha256"] = write(policy_path, policy)
    approval["unsigned_manifest_sha256"] = write(intake / "unsigned.json", manifest)
    write(approval_path, approval)
    run_path, artifact_path = root / "run.json", root / "artifact.json"
    write(run_path, run)
    write(artifact_path, artifact)
    # Only local checkout identity is synthetic; all existing source/input,
    # provenance, retained five-report and native receipt gates run unchanged.
    monkeypatch.setattr(launch, "verify_implementation", lambda *args: None)
    args = (
        ROOT,
        policy_path,
        approval_path,
        intake,
        run_path,
        artifact_path,
        root_evidence[0],
        "2026-10-03T19:00:00Z",
    )
    return args, launch.make_bundle(*args)


def test_public_bundle_seals_two_exact_six_file_commits(public_launch):
    _, value = public_launch
    assert (
        value["private_material_present"]
        is value["automatic_retry"]
        is value["release_allowed"]
        is False
    )
    for stage in ("registration", "activation"):
        record = value[stage]
        assert {row["path"] for row in record["files"]} == launch.PUBLIC_PATHS
        rows = {row["path"]: row for row in record["files"]}
        import base64

        workflow = base64.b64decode(rows[value["workflow_path"]]["content_base64"]).decode()
        assert ("false && github.repository" in workflow) is (stage == "registration")
        assert (
            record["sha"] != record["tree"]
            and len(launch.encode_bundle(value)) <= launch.MAX_BUNDLE_BYTES
        )
    assert value["registration"]["parent"] == launch.BOOTSTRAP
    assert value["activation"]["parent"] == value["registration"]["sha"]


def test_missing_original_product_gate_prevents_sealing(public_launch):
    args, _ = public_launch
    (args[3] / "evidence/BUSINESS.json").unlink()
    with pytest.raises(gate.PreparationError):
        launch.make_bundle(*args)


def test_git_objects_match_independent_git_cli(tmp_path):
    files = {path: ("public " + path + " 中文\n").encode() for path in launch.PUBLIC_PATHS}
    record = launch.commit_record(
        files,
        launch.BOOTSTRAP,
        "Register reviewed disabled CostFlow signer",
        "2026-10-03T19:00:00Z",
    )
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)

    def git(*args, raw=None, env=None):
        return (
            subprocess.check_output(["git", "-C", str(tmp_path), *args], input=raw, env=env)
            .decode()
            .strip()
        )

    for path, raw in files.items():
        sha = git("hash-object", "-w", "--stdin", raw=raw)
        git("update-index", "--add", "--cacheinfo", "100644," + sha + "," + path)
    assert git("write-tree") == record["tree"]
    # hash-object parses the canonical complete commit without requiring its
    # parent to exist; this is independent of the Python object hashing routine.
    author = record["author"]
    stamp = "1791054000 +0000"
    from datetime import datetime

    stamp = (
        str(int(datetime.fromisoformat(author["date"].replace("Z", "+00:00")).timestamp()))
        + " +0000"
    )
    actor = author["name"] + " <" + author["email"] + "> " + stamp
    raw = f"tree {record['tree']}\nparent {record['parent']}\nauthor {actor}\ncommitter {actor}\n\n{record['message']}\n".encode()
    assert git("hash-object", "-t", "commit", "--stdin", raw=raw) == record["sha"]


def test_actual_public_owner_script_check_never_writes(public_launch, tmp_path):
    _, value = public_launch
    path = tmp_path / "public-launch.json"
    path.write_bytes(launch.encode_bundle(value))
    result = run_pwsh(
        f"& '{HELPER}' -Bundle '{path}' -ApprovedBundleSha256 '{gate._sha256(path)}' -ApprovedWorkflowSha '{value['activation']['sha']}'",
        tmp_path,
    )
    assert result["passed"] is True and result["dispatch_requested"] is False
    assert result["private_values_read"] is result["release_qualified"] is False
    text = HELPER.read_text()
    assert "[string]$Mode = 'Check'" in text
    assert (
        "Import-PfxCertificate" not in text
        and "secret','set" not in text
        and "auth','login" not in text
    )
    assert text.count("'workflow','run'") == 1 and "force=$false" in text
    assert "external_state_requires_readback=$mutationAttempted" in text


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "bootstrap_changed",
        "blob_changed",
        "tree_changed",
        "commit_changed",
        "activation_changed",
        "dispatch_uncertain",
    ],
)
def test_actual_publish_order_stops_before_ref_or_dispatch_when_uncertain(
    public_launch, tmp_path, case
):
    _, value = public_launch
    path = tmp_path / "bundle.json"
    path.write_bytes(launch.encode_bundle(value))
    script = f"$ErrorActionPreference='Stop';$destination='{launch.DESTINATION}';$ApprovedWorkflowSha='{value['activation']['sha']}';$case='{case}';$value=Get-Content -Raw '{path}'|ConvertFrom-Json\n"
    script += f"$ast=[Management.Automation.Language.Parser]::ParseFile('{HELPER}',[ref]$null,[ref]$null);foreach($name in @('New-PublicCommit','Publish-ReviewedOwnerLaunch')){{$f=$ast.Find({{param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq $name}},$true);. ([scriptblock]::Create($f.Extent.Text))}}\n"
    script += r"""
$script:events=[Collections.Generic.List[string]]::new();$script:bootstrapCalls=0
function Assert-DisabledOwnerBootstrap {$script:bootstrapCalls++;if($case -eq 'bootstrap_changed' -and $script:bootstrapCalls -eq 2){throw 'changed'}}
function Assert-PublicCommit([object]$r,[string]$endpoint){if($case -eq 'activation_changed' -and $endpoint -match 'activation'){throw 'changed'}}
function Invoke-OwnerGh([string[]]$a){
 if($a[0] -ceq 'workflow'){$script:events.Add('dispatch');if($case -eq 'dispatch_uncertain'){throw 'uncertain'};return ''}
 if($a[0] -ceq 'secret'){return '[{"name":"COSTFLOW_BUILD_READ_TOKEN"},{"name":"COSTFLOW_SIGNING_LEAF_PFX_B64"},{"name":"COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"}]'}
 return 'justintanghx'
}
function Invoke-PublicApi([string]$method,[string]$endpoint,[object]$body){
 $script:events.Add($method+' '+$endpoint)
 if($endpoint -ceq ''){return @{full_name=$destination;private=$true;default_branch='main';permissions=@{admin=$true}}}
 if($endpoint -ceq 'git/blobs'){
  $sha=@($value.registration.files+$value.activation.files|Where-Object{$_.content_base64 -ceq $body.content})[0].sha
  if($case -eq 'blob_changed'){$sha='bad'};return @{sha=$sha}
 }
 if($endpoint -ceq 'git/trees'){$sha=$value.registration.tree;if($body.tree[-1].sha -ceq $value.activation.files[-1].sha -and $script:events.Where({$_ -eq 'POST git/trees'}).Count -eq 2){$sha=$value.activation.tree};if($case -eq 'tree_changed'){$sha='bad'};return @{sha=$sha}}
 if($endpoint -ceq 'git/commits'){$sha=$value.registration.sha;if($body.parents[0] -ceq $value.registration.sha){$sha=$value.activation.sha};if($case -eq 'commit_changed'){$sha='bad'};return @{sha=$sha}}
 if($endpoint -ceq 'actions/runs?per_page=1'){return @{total_count=0}}
 return @{object=@{sha=$body.sha}}
}
$passed=$false;try{Publish-ReviewedOwnerLaunch $value;$passed=$true}catch{}
@{passed=$passed;events=@($script:events);dispatches=@($script:events|Where-Object{$_ -ceq 'dispatch'}).Count}|ConvertTo-Json -Depth 4 -Compress
"""
    result = run_pwsh(script, tmp_path)
    assert result["passed"] is (case == "success")
    assert result["dispatches"] == (1 if case in {"success", "dispatch_uncertain"} else 0)
    if case in {"bootstrap_changed", "blob_changed", "tree_changed", "commit_changed"}:
        assert (
            "PATCH git/refs/heads/main" not in result["events"]
            and "POST git/refs" not in result["events"]
        )

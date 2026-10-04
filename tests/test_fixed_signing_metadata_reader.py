"""Run the actual PowerShell Git/CI reader helpers against inert local API mocks."""

import base64
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.fixed_signing_runtime import source_contract as source

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = json.loads((ROOT / "tests/fixtures/fixed-signing-source-samples.json").read_bytes())


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("change", ["valid", "latest-failed", "wrong-git-bytes", "incomplete-jobs"])
def test_actual_metadata_helpers_read_source_and_latest_ci_as_data(tmp_path, index, change):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    assert pwsh, "PowerShell is required for the source reader wiring check"
    sample = copy.deepcopy(SAMPLES["samples"][index])
    common = {
        "branches": [],
        "branch_prefixes": ["cloud/source-"],
        "events": ["push"],
        "actors": ["justintanghx"],
    }
    producer_file, ci_file = SAMPLES["producer_workflow"], SAMPLES["ci_workflow"]
    policy = {
        "producer_policy": {
            **common,
            "workflow_path": producer_file["path"],
            "artifact_name": "costflow-unsigned-product",
            "workflow_sha256": hashlib.sha256(
                base64.b64decode(producer_file["content"])
            ).hexdigest(),
        },
        "required_ci": [
            {
                **common,
                "workflow_path": ci_file["path"],
                "required_job_names": ["windows-checks"],
                "workflow_sha256": hashlib.sha256(base64.b64decode(ci_file["content"])).hexdigest(),
            }
        ],
    }
    request = {
        "source_commit": sample["commit"],
        "build_run_id": "100",
        "artifact_id": "200",
        "artifact_sha256": "1" * 64,
        "manifest_sha256": "2" * 64,
        "inventory_sha256": "3" * 64,
    }
    authority = {
        "authorization_batch": "6" * 64,
        "execution_scope": {"mode": "standing", "artifacts": []},
    }
    run = {
        "id": 100,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "head_sha": sample["commit"],
        "head_branch": "cloud/source-next",
        "event": "push",
        "path": producer_file["path"],
        "repository": {"full_name": source.REPOSITORY, "fork": False},
        "head_repository": {"full_name": source.REPOSITORY, "fork": False},
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
    }
    ci_run = {**copy.deepcopy(run), "id": 400, "path": ci_file["path"]}
    job = {
        "id": 401,
        "run_id": 400,
        "run_attempt": 1,
        "head_sha": sample["commit"],
        "name": "windows-checks",
        "status": "completed",
        "conclusion": "success",
    }
    responses = {
        "git/commits/" + sample["commit"]: {
            "sha": sample["commit"],
            "tree": {"sha": sample["tree"]},
        },
        "actions/workflows/ci.yml/runs?head_sha=" + sample["commit"] + "&per_page=100&page=1": {
            "total_count": 2,
            "workflow_runs": [ci_run, {**ci_run, "id": 399}],
        },
        "actions/runs/400/attempts/1/jobs?per_page=100&page=1": {"total_count": 1, "jobs": [job]},
    }
    for file in [*sample["source_files"], producer_file, ci_file]:
        responses["contents/" + file["path"] + "?ref=" + sample["commit"]] = file
    if change == "latest-failed":
        ci_run["conclusion"] = "failure"
    if change == "wrong-git-bytes":
        file = next(file for file in sample["source_files"] if file["path"] == "CostFlow.spec")
        file["content"] = base64.b64encode(b"evil source data").decode()
    if change == "incomplete-jobs":
        responses["actions/runs/400/attempts/1/jobs?per_page=100&page=1"]["total_count"] = 2
    (tmp_path / "input.json").write_text(
        json.dumps(
            {
                "request": request,
                "run": run,
                "policy": policy,
                "authority": authority,
                "responses": responses,
            }
        )
    )
    script = r"""$ErrorActionPreference='Stop'; Set-StrictMode -Version Latest
param_placeholder
$inputData=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'input.json') -Raw|ConvertFrom-Json -AsHashtable
$sourceHeaders=@{Authorization='Bearer OFFLINE_INERT_SENTINEL'}
function Invoke-RestMethod {param($Uri,$Headers,$TimeoutSec,$MaximumRedirection)
  if($TimeoutSec -ne 30 -or $MaximumRedirection -ne 0 -or $Headers.Authorization -cne 'Bearer OFFLINE_INERT_SENTINEL'){throw 'Fixed transport differs'}
  $prefix='https://api.github.com/repos/justintanghx/CostFlow/'
  if(-not $Uri.StartsWith($prefix,[StringComparison]::Ordinal)){throw 'Unfixed API path'}
  $suffix=$Uri.Substring($prefix.Length)
  if(-not $inputData.responses.ContainsKey($suffix)){throw 'Unmocked API call'}
  $inputData.responses[$suffix]
}
$readerPath=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'reader-path.txt') -Raw
$tokens=$null;$errors=$null;$ast=[Management.Automation.Language.Parser]::ParseFile($readerPath.Trim(),[ref]$tokens,[ref]$errors)
if(@($errors).Count){throw 'Reader parse failed'}
$names=@('Save-FixedJson','Get-SourceJson','Get-GitFile','Get-SourceProof')
foreach($function in $ast.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst]},$true)){
  if($function.Name -in $names){. ([ScriptBlock]::Create($function.Extent.Text))}
}
$proof=Get-SourceProof $inputData.request $inputData.run $inputData.policy $inputData.authority
Save-FixedJson (Join-Path $PSScriptRoot 'proof.json') $proof
""".replace("param_placeholder\n", "")
    (tmp_path / "reader-path.txt").write_text(
        str(ROOT / "scripts/Get-CostFlowFixedSigningMetadata.ps1")
    )
    (tmp_path / "check.ps1").write_text(script)
    env = {
        key: value
        for key, value in os.environ.items()
        if not re.search(r"TOKEN|COSTFLOW_SIGNING_LEAF", key)
    }
    for key, child in [
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
    ]:
        env[key] = str(tmp_path / child)
    result = subprocess.run(
        [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(tmp_path / "check.ps1")],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if change == "incomplete-jobs":
        assert result.returncode != 0
        return
    assert result.returncode == 0, result.stdout + result.stderr
    proof = json.loads((tmp_path / "proof.json").read_bytes())
    base = json.loads(
        (ROOT / "scripts/fixed_signing_runtime/cloud_signing_policy.json").read_bytes()
    )
    if change != "valid":
        with pytest.raises(source.gate.PreparationError):
            source.derive_profile(base, request, policy, run, proof, authority)
    else:
        derived = source.derive_profile(base, request, policy, run, proof, authority)
        assert derived["source"]["commit"] == sample["commit"]
        assert derived["source"]["release_version"] == sample["release_version"]
        assert {k: v for k, v in derived.items() if k not in {"source", "recipe_sha256"}} == {
            k: v for k, v in base.items() if k not in {"source", "recipe_sha256"}
        }

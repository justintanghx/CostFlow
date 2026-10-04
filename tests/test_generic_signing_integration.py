"""Verify the integrated readers against the reviewed patch with inert API data.

Synthetic observations test the data contract, not cloud CI or native signing.
The frozen patch base is read from Git; patched bytes must equal installed sources.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "docs/generic-producer/signing-source-contract.patch"
PATCH_BASE = "0d605f42fe1e8f9a625ae66afef2bf956d352b6d"
FILES = (
    "scripts/fixed_signing_runtime/source_contract.py",
    "scripts/cloud_fixed_signing.py",
    "scripts/Get-CostFlowFixedSigningMetadata.ps1",
)
BASE = json.loads((ROOT / "scripts/fixed_signing_runtime/cloud_signing_policy.json").read_bytes())
CODE = "c" * 40
PRODUCT = "a" * 40
TREE = "b" * 40
CI_PATH = ".github/workflows/ci.yml"
PRODUCER_PATH = ".github/workflows/cloud-unsigned-generic.yml"
BRANCH = "cloud/generic-product/example"
OWNER = "justintanghx"
REPO = "justintanghx/CostFlow"
CI_JOBS = ["windows-checks", "postgres-linux", "postgres-coverage"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(path, data):
    return {
        "path": path,
        "type": "file",
        "encoding": "base64",
        "size": len(data),
        "sha": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
        "content": base64.b64encode(data).decode() + "\n",
    }


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def patch_tool():
    executable = shutil.which("patch")
    if executable:
        return executable
    # Retained Windows CI supplies Git Bash; its tools may be outside PATH.
    bash = os.environ.get("COSTFLOW_TEST_BASH")
    if bash:
        candidate = Path(bash).resolve().parent.parent / "usr/bin/patch.exe"
        if candidate.is_file():
            return str(candidate)
    pytest.fail("GNU patch is required; use retained Git Bash tools on Windows")


@pytest.fixture
def patched(tmp_path, monkeypatch):
    before = {relative: (ROOT / relative).read_bytes() for relative in FILES}
    copies = tmp_path / "patched"
    for relative in FILES:
        # Read-only Git objects preserve canonical bytes on Windows checkouts.
        canonical = subprocess.run(
            ["git", "-C", str(ROOT), "show", PATCH_BASE + ":" + relative],
            capture_output=True,
            timeout=10,
        )
        assert canonical.returncode == 0, "Canonical signing source Git blob unavailable"
        target = copies / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical.stdout)
    result = subprocess.run(
        [patch_tool(), "--batch", "--forward", "-p1", "-i", str(PATCH)],
        cwd=copies,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {relative: (copies / relative).read_bytes() for relative in FILES} == before
    source = load_module("generic_patched_source_contract", copies / FILES[0])
    fixed = load_module("generic_patched_cloud_fixed_signing", copies / FILES[1])
    monkeypatch.setattr(fixed, "source_contract", source)
    yield source, fixed, copies
    assert {relative: (ROOT / relative).read_bytes() for relative in FILES} == before


def run(commit, identity, path, branch, event):
    return {
        "id": identity,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "head_sha": commit,
        "head_commit": {"id": commit},
        "head_branch": branch,
        "event": event,
        "path": path,
        "repository": {"full_name": REPO, "fork": False},
        "head_repository": {"full_name": REPO, "fork": False},
        "actor": {"login": OWNER},
        "triggering_actor": {"login": OWNER},
        "pull_requests": [],
    }


def sample(source, event="pull_request", product=PRODUCT):
    producer_bytes = b"name: inert generic producer fixture\n# no execution\n"
    archived = json.loads((ROOT / "tests/fixtures/fixed-signing-source-samples.json").read_bytes())
    ci_bytes = source._git_bytes(archived["ci_workflow"], CI_PATH)
    assert sha(ci_bytes) == "de16ed9d516ff863c1be60b0d30f860addd24c728428c0c917ab9763d503e2c2"
    policy = {
        "producer_policy": {
            "workflow_path": PRODUCER_PATH,
            "workflow_sha256": sha(producer_bytes),
            "code_commit": CODE,
            "branches": ["costflow-unsigned-generic-v1"],
            "branch_prefixes": [],
            "events": ["workflow_dispatch"],
            "actors": [OWNER],
            "artifact_name": "costflow-unsigned-product",
        },
        "required_ci": [
            {
                "workflow_path": CI_PATH,
                "workflow_sha256": sha(ci_bytes),
                "source_route": "main-or-owner-product-pr-v1",
                "branches": ["main", "master"],
                "branch_prefixes": ["cloud/generic-product/"],
                "events": ["push", "pull_request"],
                "actors": [OWNER],
                "required_job_names": CI_JOBS.copy(),
            }
        ],
    }
    request = {
        "source_commit": product,
        "build_run_id": "100",
        "artifact_id": "200",
        "artifact_sha256": "1" * 64,
        "manifest_sha256": "2" * 64,
        "inventory_sha256": "3" * 64,
    }
    producer = run(CODE, 100, PRODUCER_PATH, "costflow-unsigned-generic-v1", "workflow_dispatch")
    branch = BRANCH if event == "pull_request" else "main"
    ci_run = run(product, 400, CI_PATH, branch, event)
    pull_request = None
    if event == "pull_request":
        summary = {
            "number": 37,
            "url": "https://untrusted.invalid/never-follow-this",
            "head": {"ref": BRANCH, "sha": product},
            "base": {"ref": "main", "sha": "d" * 40},
        }
        ci_run["pull_requests"] = [summary]
        pull_request = {
            "number": 37,
            "state": "open",
            "merged": False,
            "user": {"login": OWNER},
            "head": {
                "ref": BRANCH,
                "sha": product,
                "repo": {"full_name": REPO, "fork": False},
            },
            "base": {
                "ref": "main",
                "sha": "d" * 40,
                "repo": {"full_name": REPO, "fork": False},
            },
        }
    files = {
        ".python-version": b"3.13.7\n",
        "costflow/__init__.py": b'__version__ = "2.4.8-rc.1"\n',
        "requirements/cloud-locks.json": b'{"inert":"data lock"}\n',
        "CostFlow.spec": b"raise RuntimeError('product recipe must never run in signer')\n",
        "scripts/cloud_dev.py": b"raise RuntimeError('product code must never run in signer')\n",
    }
    proof = {
        "schema": source.PROOF_SCHEMA,
        "source_commit": {"sha": product, "tree": {"sha": TREE}},
        "source_files": [blob(path, data) for path, data in files.items()],
        "producer_workflow": blob(PRODUCER_PATH, producer_bytes),
        "required_ci": [
            {
                "workflow_path": CI_PATH,
                "runs": [
                    {
                        "run": ci_run,
                        "workflow": blob(CI_PATH, ci_bytes),
                        "jobs": {
                            "attempt": 1,
                            "total_count": 3,
                            "jobs": [
                                {
                                    "id": 401 + index,
                                    "run_id": 400,
                                    "run_attempt": 1,
                                    "head_sha": product,
                                    "name": name,
                                    "status": "completed",
                                    "conclusion": "success",
                                }
                                for index, name in enumerate(CI_JOBS)
                            ],
                        },
                        "pull_request": pull_request,
                    }
                ],
            }
        ],
    }
    artifact = {
        "id": 200,
        "expired": False,
        "name": "costflow-unsigned-product",
        "size_in_bytes": 4096,
        "digest": "sha256:" + request["artifact_sha256"],
        "workflow_run": {
            "id": 100,
            "head_sha": CODE,
            "head_branch": producer["head_branch"],
        },
    }
    authority = {
        "authorization_batch": "e" * 64,
        "execution_scope": {"mode": "standing", "artifacts": []},
    }
    return request, policy, producer, proof, authority, artifact


def derive(source, values):
    return source.derive_profile(BASE, *values[:5])


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_fixed_producer_code_supports_two_dynamic_products_without_source_execution(patched, event):
    source, fixed, _ = patched
    first = sample(source, event)
    second = sample(source, event, product="f" * 40)
    second[3]["source_commit"]["tree"]["sha"] = "9" * 40
    second[3]["source_files"][1] = blob("costflow/__init__.py", b'__version__ = "2.4.9"\n')
    before = copy.deepcopy((first, second))
    profiles = []
    for values in (first, second):
        request, policy, producer, _, authority, artifact = values
        source.validate_strategy(policy)
        fixed.verify_producer(request, policy, producer, artifact, authority)
        profiles.append(derive(source, values))
    assert profiles[0]["source"] != profiles[1]["source"]
    assert profiles[1]["source"]["release_version"] == "2.4.9"
    assert first[2]["head_sha"] == second[2]["head_sha"] == CODE != PRODUCT
    for profile in profiles:
        assert {k: v for k, v in profile.items() if k not in {"source", "recipe_sha256"}} == {
            k: v for k, v in BASE.items() if k not in {"source", "recipe_sha256"}
        }
    assert (first, second) == before


@pytest.mark.parametrize(
    "mutation",
    [
        "producer-product-confusion", "producer-code-drift", "producer-workflow-drift",
        "producer-branch", "producer-event", "producer-actor", "producer-fork", "producer-rerun",
        "ci-product-confusion", "ci-merge-sha", "ci-workflow-drift", "ci-failure", "ci-rerun",
        "ci-actor", "ci-fork", "job-failure", "job-missing", "job-product-confusion",
        "pr-current-head", "pr-summary-head", "pr-base", "pr-base-fork", "pr-head-fork",
        "pr-repo", "pr-author", "pr-number", "pr-summary-number", "pr-extra", "pr-closed",
        "pr-run-ref", "pr-current-ref", "pr-main-branch", "pr-proof-missing", "pr-merge-state",
        "source-sha", "source-blob", "extra-input", "extra-ci-run",
    ],
)
def test_tampered_producer_ci_and_current_pr_proofs_are_rejected(patched, mutation):
    source, fixed, _ = patched
    values = sample(source)
    request, _, producer, proof, authority, artifact = values
    item = proof["required_ci"][0]["runs"][0]
    ci = item["run"]
    pr = item["pull_request"]
    if mutation in {"producer-product-confusion", "producer-code-drift"}:
        producer["head_sha"] = PRODUCT if mutation.endswith("confusion") else "9" * 40
        producer["head_commit"]["id"] = producer["head_sha"]
        artifact["workflow_run"]["head_sha"] = producer["head_sha"]
    elif mutation == "producer-workflow-drift":
        proof["producer_workflow"] = blob(PRODUCER_PATH, b"changed producer")
    elif mutation == "producer-branch":
        producer["head_branch"] = "main"
    elif mutation == "producer-event":
        producer["event"] = "push"
    elif mutation == "producer-actor":
        producer["actor"]["login"] = "other"
    elif mutation == "producer-fork":
        producer["head_repository"]["fork"] = True
    elif mutation == "producer-rerun":
        producer["run_attempt"] = 2
    elif mutation in {"ci-product-confusion", "ci-merge-sha"}:
        ci["head_sha"] = CODE if mutation.endswith("confusion") else "8" * 40
    elif mutation == "ci-workflow-drift":
        item["workflow"] = blob(CI_PATH, b"changed CI")
    elif mutation == "ci-failure":
        ci["conclusion"] = "failure"
    elif mutation == "ci-rerun":
        ci["run_attempt"] = 2
    elif mutation == "ci-actor":
        ci["triggering_actor"]["login"] = "other"
    elif mutation == "ci-fork":
        ci["head_repository"]["fork"] = True
    elif mutation == "job-failure":
        item["jobs"]["jobs"][0]["conclusion"] = "failure"
    elif mutation == "job-missing":
        item["jobs"]["jobs"][0]["name"] = "unrelated"
    elif mutation == "job-product-confusion":
        item["jobs"]["jobs"][0]["head_sha"] = CODE
    elif mutation == "pr-current-head":
        pr["head"]["sha"] = "9" * 40
    elif mutation == "pr-summary-head":
        ci["pull_requests"][0]["head"]["sha"] = "9" * 40
    elif mutation == "pr-base":
        pr["base"]["ref"] = ci["pull_requests"][0]["base"]["ref"] = "feature"
    elif mutation == "pr-base-fork":
        pr["base"]["repo"]["fork"] = True
    elif mutation == "pr-head-fork":
        pr["head"]["repo"]["fork"] = True
    elif mutation == "pr-repo":
        pr["head"]["repo"]["full_name"] = "someone/CostFlow"
    elif mutation == "pr-author":
        pr["user"]["login"] = "other"
    elif mutation == "pr-number":
        pr["number"] += 1
    elif mutation == "pr-summary-number":
        ci["pull_requests"][0]["number"] = True
    elif mutation == "pr-extra":
        ci["pull_requests"].append(copy.deepcopy(ci["pull_requests"][0]))
    elif mutation == "pr-closed":
        pr["state"] = "closed"
    elif mutation == "pr-run-ref":
        ci["head_branch"] = "cloud/generic-product/other"
    elif mutation == "pr-current-ref":
        pr["head"]["ref"] = "cloud/generic-product/other"
    elif mutation == "pr-main-branch":
        ci["head_branch"] = pr["head"]["ref"] = ci["pull_requests"][0]["head"]["ref"] = "main"
    elif mutation == "pr-proof-missing":
        item.pop("pull_request")
    elif mutation == "pr-merge-state":
        pr["merged"] = True
    elif mutation == "source-sha":
        proof["source_commit"]["sha"] = CODE
    elif mutation == "source-blob":
        proof["source_files"][0]["content"] = base64.b64encode(b"unbound source").decode()
    elif mutation == "extra-input":
        request["code_commit"] = CODE
    elif mutation == "extra-ci-run":
        proof["required_ci"][0]["runs"].append(copy.deepcopy(item))
    with pytest.raises(source.gate.PreparationError):
        derive(source, values)
    if mutation.startswith("producer-") and mutation != "producer-workflow-drift":
        with pytest.raises(fixed.gate.PreparationError):
            fixed.verify_producer(request, values[1], producer, artifact, authority)


@pytest.mark.parametrize("change", ["cloud-push", "pr-on-push", "summary-on-push"])
def test_push_event_cannot_use_pr_branch_or_proof(patched, change):
    source, _, _ = patched
    values = sample(source, "push")
    item = values[3]["required_ci"][0]["runs"][0]
    if change == "cloud-push":
        item["run"]["head_branch"] = BRANCH
    elif change == "pr-on-push":
        item["pull_request"] = sample(source)[3]["required_ci"][0]["runs"][0]["pull_request"]
    else:
        item["run"]["pull_requests"] = [{"number": 37}]
    with pytest.raises(source.gate.PreparationError):
        derive(source, values)


@pytest.mark.parametrize(
    "change",
    ["producer-path", "producer-code-type", "producer-short-code", "producer-branch",
     "producer-prefix", "producer-event", "producer-actor", "ci-route", "ci-path",
     "ci-branches", "ci-prefix", "ci-events", "ci-actor", "ci-jobs", "extra-field"],
)
def test_new_optional_fields_allow_only_exact_bounded_policy(patched, change):
    source, _, _ = patched
    policy = sample(source)[1]
    producer, ci = policy["producer_policy"], policy["required_ci"][0]
    mutations = {
        "producer-path": (producer, "workflow_path", ".github/workflows/arbitrary.yml"),
        "producer-code-type": (producer, "code_commit", 123),
        "producer-short-code": (producer, "code_commit", "c" * 39),
        "producer-branch": (producer, "branches", ["main"]),
        "producer-prefix": (producer, "branch_prefixes", ["cloud/generic/"]),
        "producer-event": (producer, "events", ["push"]),
        "producer-actor": (producer, "actors", ["other"]),
        "ci-route": (ci, "source_route", "arbitrary"),
        "ci-path": (ci, "workflow_path", ".github/workflows/arbitrary.yml"),
        "ci-branches": (ci, "branches", ["main", "master", "feature"]),
        "ci-prefix": (ci, "branch_prefixes", ["cloud/"]),
        "ci-events": (ci, "events", ["push", "pull_request", "workflow_dispatch"]),
        "ci-actor": (ci, "actors", ["other"]),
        "ci-jobs": (ci, "required_job_names", ["windows-checks"]),
        "extra-field": (producer, "source_commit", PRODUCT),
    }
    target, field, value = mutations[change]
    target[field] = value
    with pytest.raises(source.gate.PreparationError):
        source.validate_strategy(policy)


def test_blank_code_commit_is_preparation_only(patched):
    source, _, _ = patched
    values = sample(source)
    values[1]["execution_enabled"] = False
    values[1]["producer_policy"]["code_commit"] = ""
    source.validate_strategy(values[1])
    with pytest.raises(source.gate.PreparationError):
        derive(source, values)
    values[1]["execution_enabled"] = True
    with pytest.raises(source.gate.PreparationError):
        source.validate_strategy(values[1])


def test_frozen_initial_installation_policy_accepts_product_data_and_exact_legacy(patched):
    source, fixed, _ = patched
    request, _, producer, proof, authority, _ = sample(source)
    policy = json.loads((ROOT / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    freeze = json.loads((ROOT / "docs/generic-producer/FROZEN_INSTALLATION.json").read_bytes())
    fixed.check_policy(policy)
    assert policy["producer_policy"] == freeze["signing_producer_rule"]
    candidate = freeze["candidate"]["commit"]
    assert candidate != request["source_commit"]
    # The historical object-only freeze binds its original Git base; current
    # producer delivery changes must not rewrite that preserved evidence.
    frozen_base = subprocess.check_output(
        ["git", "-C", str(ROOT), "show", freeze["preparation_base"]["commit"] + ":" + PRODUCER_PATH],
        timeout=10,
    )
    assert sha(frozen_base) == freeze["overlays"][0]["base"]["sha256"]
    raw = frozen_base.replace(
        b" (disabled)\n", b" (offline installation candidate)\n", 1
    ).replace(b"      false && github.repository", b"      github.repository", 1)
    assert sha(raw) == freeze["workflow_sha256"] == policy["producer_policy"]["workflow_sha256"]
    producer["head_sha"] = producer["head_commit"]["id"] = candidate
    proof["producer_workflow"] = blob(PRODUCER_PATH, raw)
    profile = source.derive_profile(BASE, request, policy, producer, proof, authority)
    assert profile["source"]["commit"] == request["source_commit"]
    producer["head_sha"] = producer["head_commit"]["id"] = request["source_commit"]
    with pytest.raises(source.gate.PreparationError):
        source.derive_profile(BASE, request, policy, producer, proof, authority)

    from tests.test_fixed_signing_source_contract import legacy_sample
    from tests.test_fixed_signing_source_contract import sample as legacy_fixture
    legacy = legacy_sample(legacy_fixture.__wrapped__())
    legacy[1].clear()
    legacy[1].update(policy)
    assert source.derive_profile(BASE, *legacy) == BASE


def test_retained_legacy_and_original_policy_paths_on_patched_modules(patched, tmp_path):
    _, _, copies = patched
    harness = tmp_path / "retained.py"
    harness.write_text(
        "import importlib.util, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "def load(name, path):\n"
        "    spec = importlib.util.spec_from_file_location(name, path)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    sys.modules[name] = module\n"
        "    spec.loader.exec_module(module)\n"
        "    return module\n"
        "import scripts.fixed_signing_runtime as package\n"
        f"package.source_contract=load('scripts.fixed_signing_runtime.source_contract', {str(copies / FILES[0])!r})\n"
        "import scripts\n"
        f"scripts.cloud_fixed_signing=load('scripts.cloud_fixed_signing', {str(copies / FILES[1])!r})\n"
        "import pytest\n"
        f"sys.exit(pytest.main(['-q', {str(ROOT / 'tests/test_fixed_signing_source_contract.py')!r}, "
        f"{str(ROOT / 'tests/test_cloud_fixed_signing.py')!r}]))\n"
    )
    result = subprocess.run(
        [sys.executable, str(harness)], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "passed" in result.stdout


def reader_proof(copies, values, tmp_path, change, response_kind):
    request, policy, producer, proof, authority, _ = copy.deepcopy(values)
    item = proof["required_ci"][0]["runs"][0]
    ci_run = item["run"]
    responses = {
        "git/commits/" + request["source_commit"]: proof["source_commit"],
        "contents/" + PRODUCER_PATH + "?ref=" + CODE: proof["producer_workflow"],
        "contents/" + CI_PATH + "?ref=" + request["source_commit"]: item["workflow"],
        "actions/workflows/ci.yml/runs?head_sha=" + request["source_commit"] + "&per_page=100&page=1": {
            "total_count": 2,
            "workflow_runs": [ci_run, {**copy.deepcopy(ci_run), "id": 399}],
        },
        "actions/runs/400/attempts/1/jobs?per_page=100&page=1": {
            "total_count": 3, "jobs": item["jobs"]["jobs"]
        },
    }
    for file in proof["source_files"]:
        responses["contents/" + file["path"] + "?ref=" + request["source_commit"]] = file
    if ci_run["event"] == "pull_request":
        responses["pulls/37"] = item["pull_request"]
    if change == "latest-failed":
        ci_run["conclusion"] = "failure"
    elif change == "latest-rerun":
        ci_run["run_attempt"] = 2
    elif change == "stale-pr":
        responses["pulls/37"]["head"]["sha"] = "9" * 40
    elif change == "two-prs":
        ci_run["pull_requests"].append(copy.deepcopy(ci_run["pull_requests"][0]))
    elif change == "boolean-number":
        ci_run["pull_requests"][0]["number"] = True
    elif change == "incomplete-jobs":
        responses["actions/runs/400/attempts/1/jobs?per_page=100&page=1"]["total_count"] = 4
    data = {
        "request": request, "run": producer, "policy": policy, "authority": authority,
        "responses": responses, "response_kind": response_kind,
    }
    (tmp_path / "input.json").write_text(json.dumps(data))
    (tmp_path / "reader-path.txt").write_text(str(copies / FILES[2]))
    harness = r"""$ErrorActionPreference='Stop'; Set-StrictMode -Version Latest
$inputData=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'input.json') -Raw|ConvertFrom-Json -AsHashtable
$sourceHeaders=@{Authorization='Bearer OFFLINE_INERT_SENTINEL'}
$observed=[Collections.Generic.List[string]]::new()
function Invoke-RestMethod {param($Uri,$Headers,$TimeoutSec,$MaximumRedirection)
  if($TimeoutSec -ne 30 -or $MaximumRedirection -ne 0 -or $Headers.Authorization -cne 'Bearer OFFLINE_INERT_SENTINEL'){throw 'Fixed transport differs'}
  $prefix='https://api.github.com/repos/justintanghx/CostFlow/'
  if(-not $Uri.StartsWith($prefix,[StringComparison]::Ordinal)){throw 'Unfixed API path'}
  $suffix=$Uri.Substring($prefix.Length)
  $observed.Add($suffix)
  if(-not $inputData.responses.ContainsKey($suffix)){throw 'Unmocked API call'}
  if($inputData.response_kind -ceq 'object') {return ($inputData.responses[$suffix]|ConvertTo-Json -Depth 30|ConvertFrom-Json)}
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
Save-FixedJson (Join-Path $PSScriptRoot 'observed.json') @($observed.ToArray())
"""
    (tmp_path / "reader.ps1").write_text(harness)
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    assert pwsh, "PowerShell is required for actual reader execution"
    env = {key: value for key, value in os.environ.items() if not re.search(r"TOKEN|COSTFLOW_SIGNING_LEAF", key)}
    for key, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[key] = str(tmp_path / child)
    return subprocess.run(
        [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(tmp_path / "reader.ps1")],
        env=env, capture_output=True, text=True, timeout=30,
    )


@pytest.mark.parametrize("response_kind", ["object", "hashtable"])
@pytest.mark.parametrize(
    "event,change",
    [("push", "valid"), ("pull_request", "valid"), ("pull_request", "latest-failed"),
     ("pull_request", "latest-rerun"), ("pull_request", "stale-pr"),
     ("pull_request", "two-prs"), ("pull_request", "boolean-number"),
     ("pull_request", "incomplete-jobs")],
)
def test_actual_powershell_reader_uses_fixed_code_current_pr_and_latest_run(
    patched, tmp_path, event, change, response_kind
):
    source, _, copies = patched
    values = sample(source, event)
    result = reader_proof(copies, values, tmp_path, change, response_kind)
    if change in {"two-prs", "boolean-number", "incomplete-jobs"}:
        assert result.returncode != 0
        return
    assert result.returncode == 0, result.stdout + result.stderr
    observed = json.loads((tmp_path / "observed.json").read_bytes())
    assert "contents/" + PRODUCER_PATH + "?ref=" + CODE in observed
    assert "contents/" + PRODUCER_PATH + "?ref=" + PRODUCT not in observed
    assert all(not endpoint.startswith("https:") for endpoint in observed)
    if event == "pull_request":
        assert "pulls/37" in observed
    else:
        assert not any(endpoint.startswith("pulls/") for endpoint in observed)
    values = list(values)
    values[3] = json.loads((tmp_path / "proof.json").read_bytes())
    assert values[3]["required_ci"][0]["runs"][0]["run"]["id"] == 400
    if change == "valid":
        assert derive(source, values)["source"]["commit"] == PRODUCT
    else:
        with pytest.raises(source.gate.PreparationError):
            derive(source, values)

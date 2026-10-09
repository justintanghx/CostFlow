"""Reuse retained CostFlow contracts on a disabled patch over verified text.

All runs, jobs, future installation SHAs and artifacts below are inert fixtures.
No producer main, real API, certificate, native helper or signing call is used.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
FUTURE_CODE = "c" * 40  # Synthetic only; never an installed producer identity.


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def modules(tmp_path_factory):
    reference = Path(os.environ["COSTFLOW_SIGNING_TEXT_REFERENCE"])
    producer = Path(os.environ["COSTFLOW_PRODUCER_TEXT_REFERENCE"])
    manifest = json.loads((HERE / "sourcehash.json").read_bytes())
    assert subprocess.check_output(
        ["git", "-C", str(producer), "rev-parse", "HEAD", "HEAD^{tree}"], timeout=10
    ).decode().splitlines() == [
        manifest["producer"]["preparation_commit"], manifest["producer"]["preparation_tree"]
    ]
    retained_hashes = {
        "tests/test_generic_signing_integration.py":
            "a4ae268fcbbd42ed08a21e7020f493f0eb99960f9fd0e962e76aa875b2fc3391",
        "tests/test_cloud_fixed_signing.py":
            "aee6102b0de1f3967d094bcb7a63a1eb9c2637f42da71c5dbdcf6e9fbe64353b",
    }
    for path, digest in retained_hashes.items():
        assert sha((producer / path).read_bytes()) == digest
    before = {row["path"]: (reference / row["path"]).read_bytes()
              for row in manifest["files"]}
    assert all(sha(before[row["path"]]) == row["base_sha256"]
               for row in manifest["files"])
    candidate = tmp_path_factory.mktemp("disabled-signing-rebind") / "candidate"
    shutil.copytree(reference, candidate)
    patch = HERE / manifest["patch"]["filename"]
    assert sha(patch.read_bytes()) == manifest["patch"]["sha256"]
    result = subprocess.run(
        ["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", str(patch)],
        cwd=candidate, capture_output=True, timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(sha((candidate / row["path"]).read_bytes()) == row["candidate_sha256"]
               for row in manifest["files"])
    sys.path.insert(0, str(candidate))
    fixed = load_module("scripts.cloud_fixed_signing", candidate / "scripts/cloud_fixed_signing.py")
    source = fixed.source_contract
    runtime = load_module("rebind_disabled_runtime", candidate / "scripts/cloud_fixed_signing_runtime.py")
    old_source = load_module("rebind_original_source", reference / "scripts/fixed_signing_runtime/source_contract.py")
    old_fixed = load_module("rebind_original_fixed", reference / "scripts/cloud_fixed_signing.py")
    old_fixed.source_contract = old_source
    integration = load_module("rebind_retained_integration", producer / "tests/test_generic_signing_integration.py")
    byte_tests = load_module("rebind_retained_bytes", producer / "tests/test_cloud_fixed_signing.py")
    policy = json.loads((candidate / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    current_ci = subprocess.check_output([
        "git", "-C", str(REPO), "show",
        manifest["base"]["commit"] + ":.github/workflows/ci.yml",
    ], timeout=10)
    workflow = (producer / "docs/generic-producer/registration-v7.prepared.yml").read_bytes()
    assert sha(current_ci) == policy["required_ci"][0]["workflow_sha256"]
    assert sha(workflow) == policy["producer_policy"]["workflow_sha256"]
    yield dict(reference=reference, producer=producer, candidate=candidate,
               manifest=manifest, fixed=fixed, source=source, runtime=runtime,
               old_source=old_source, old_fixed=old_fixed, integration=integration,
               byte_tests=byte_tests, policy=policy, current_ci=current_ci, workflow=workflow)
    assert {path: (reference / path).read_bytes() for path in before} == before


@pytest.fixture
def rebound(modules, monkeypatch):
    retained = modules["integration"]
    original_sample = retained.sample
    monkeypatch.setattr(retained, "CI_JOBS", modules["source"].CI_JOBS.copy())

    def sample(source, event="pull_request", product=retained.PRODUCT):
        values = original_sample(source, event, product)
        request, _, producer, proof, authority, artifact = values
        policy = copy.deepcopy(modules["policy"])
        policy["producer_policy"]["code_commit"] = FUTURE_CODE
        producer["head_branch"] = policy["producer_policy"]["branches"][0]
        artifact["workflow_run"]["head_branch"] = producer["head_branch"]
        proof["producer_workflow"] = retained.blob(retained.PRODUCER_PATH, modules["workflow"])
        ci = proof["required_ci"][0]["runs"][0]
        ci["workflow"] = retained.blob(retained.CI_PATH, modules["current_ci"])
        ci["jobs"]["total_count"] = len(ci["jobs"]["jobs"])
        return request, policy, producer, proof, authority, artifact

    monkeypatch.setattr(retained, "sample", sample)
    return retained, (modules["source"], modules["fixed"], modules["candidate"])


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_retained_positive_contract_with_exact_v7_and_current_ci_bytes(rebound, event):
    retained, patched = rebound
    retained.test_fixed_producer_code_supports_two_dynamic_products_without_source_execution(patched, event)


def test_installed_v7_rejects_new_producer_and_v8_rejects_old_ci(modules, rebound):
    retained, _ = rebound
    values = retained.sample(modules["source"])
    request, _, producer, proof, authority, artifact = values
    old_policy = json.loads((modules["reference"] / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    modules["old_fixed"].check_policy(old_policy)
    with pytest.raises(modules["old_fixed"].gate.PreparationError) as caught:
        modules["old_fixed"].verify_producer(request, old_policy, producer, artifact, authority)
    assert caught.value.code == "FIXED_PRODUCER_NOT_APPROVED"
    old_ci = (modules["producer"] / "tests/fixtures/generic-producer-v6-ci.yml").read_bytes()
    assert sha(old_ci) == old_policy["required_ci"][0]["workflow_sha256"]
    proof["required_ci"][0]["runs"][0]["workflow"] = retained.blob(retained.CI_PATH, old_ci)
    with pytest.raises(modules["source"].gate.PreparationError) as caught:
        retained.derive(modules["source"], values)
    assert caught.value.code == "FIXED_SOURCE_WORKFLOW_CHANGED"


@pytest.mark.parametrize("mutation", [
    "producer-product-confusion", "producer-code-drift", "producer-workflow-drift",
    "producer-branch", "producer-actor", "producer-fork", "producer-rerun",
    "ci-product-confusion", "ci-workflow-drift", "ci-failure", "ci-rerun",
    "job-failure", "job-missing", "job-product-confusion", "source-sha", "extra-ci-run",
])
def test_retained_cross_source_identity_attempt_and_job_rejections(rebound, mutation):
    retained, patched = rebound
    retained.test_tampered_producer_ci_and_current_pr_proofs_are_rejected(patched, mutation)


@pytest.mark.parametrize("name", ["windows-a", "windows-b", "windows-c",
                                "postgres-server", "postgres-publication", "postgres-coverage"])
def test_every_required_job_must_succeed(modules, rebound, name):
    retained, _ = rebound
    values = retained.sample(modules["source"])
    job = next(row for row in values[3]["required_ci"][0]["runs"][0]["jobs"]["jobs"]
               if row["name"] == name)
    job["conclusion"] = "skipped"
    with pytest.raises(modules["source"].gate.PreparationError) as caught:
        retained.derive(modules["source"], values)
    assert caught.value.code == "FIXED_SOURCE_REQUIRED_JOB"


@pytest.mark.parametrize("kind", ["job", "artifact"])
def test_cross_run_stitching_rejects_otherwise_valid_current_binding(modules, rebound, kind):
    retained, _ = rebound
    values = retained.sample(modules["source"])
    request, policy, producer, proof, authority, artifact = values
    modules["fixed"].verify_producer(request, policy, producer, artifact, authority)
    if kind == "job":
        proof["required_ci"][0]["runs"][0]["jobs"]["jobs"][0]["run_id"] += 1
        with pytest.raises(modules["source"].gate.PreparationError) as caught:
            retained.derive(modules["source"], values)
        assert caught.value.code == "FIXED_SOURCE_REQUIRED_JOB"
    else:
        artifact["workflow_run"]["id"] += 1
        with pytest.raises(modules["fixed"].gate.PreparationError) as caught:
            modules["fixed"].verify_producer(request, policy, producer, artifact, authority)
        assert caught.value.code == "FIXED_ARTIFACT_PROVENANCE"


@pytest.mark.parametrize("kind", ["duplicate", "cancelled_prior", "rerun", "truncated"])
def test_retained_replay_and_incomplete_history_rejections(modules, tmp_path, kind):
    retained = modules["byte_tests"]
    fixture = retained.candidate.__wrapped__(tmp_path)
    retained.test_duplicate_uncertain_cancelled_and_incomplete_history_blocks(fixture, kind)


@pytest.mark.parametrize("kind", ["extra_target", "second_main", "size", "final_change"])
def test_retained_target_size_and_original_byte_rejections(modules, tmp_path, monkeypatch, kind):
    retained = modules["byte_tests"]
    fixture = retained.candidate.__wrapped__(tmp_path)
    retained.test_complete_byte_source_unique_target_and_final_readback(fixture, monkeypatch, kind)


@pytest.mark.parametrize("target", ["CostFlow-Setup.exe", "stub.exe", "CostFlow_ExecutionStub.exe",
    "CostFlow-win-Setup.exe", "CostFlow-Full-Setup-2.4.7-rc.1.exe"])
def test_setup_and_stub_cannot_be_added_even_with_rehashed_manifest(modules, tmp_path, target):
    fixture = modules["byte_tests"].candidate.__wrapped__(tmp_path)
    request, policy, _, artifact, _, _, path, outer, transport = fixture
    manifest = json.loads(path.read_bytes())
    manifest["sign_targets"].append(target)
    path.write_bytes(modules["fixed"].encoded(manifest))
    request["manifest_sha256"] = sha(path.read_bytes())
    with pytest.raises(modules["fixed"].gate.PreparationError) as caught:
        modules["fixed"].verify_bytes(request, policy, artifact, path, outer, transport)
    assert caught.value.code == "FIXED_MANIFEST_SCOPE"


def test_pending_installation_pin_and_disabled_execution_fail_closed(modules, rebound, monkeypatch):
    retained, _ = rebound
    values = retained.sample(modules["source"])
    policy = modules["policy"]
    assert policy["producer_policy"]["code_commit"] == ""
    modules["fixed"].check_policy(policy)
    with pytest.raises(modules["source"].gate.PreparationError):
        modules["source"].derive_profile(retained.BASE, values[0], policy, *values[2:5])
    plan = modules["fixed"].dispatch_plan(values[0], policy)
    assert all(plan[field] is False for field in ["request_sent", "execution_allowed",
                                                "signing_allowed", "release_allowed", "deploy_allowed"])

    def forbidden_native(*args):
        raise AssertionError("disabled preparation reached a native acceptance check")

    monkeypatch.setattr(modules["runtime"], "check_core_readiness", forbidden_native)
    authority = json.loads((modules["candidate"] / "scripts/cloud_fixed_signing_authority.json").read_bytes())
    assert authority["enabled"] is False
    with pytest.raises(modules["fixed"].gate.PreparationError) as caught:
        modules["runtime"].check_authority(policy, authority, {}, sha(modules["fixed"].encoded(policy)))
    assert caught.value.code == "FIXED_EXECUTION_DISABLED"


def test_only_exact_ref_substitutions_no_new_scope_or_permission(modules):
    original, candidate = modules["reference"], modules["candidate"]
    source_path = "scripts/fixed_signing_runtime/source_contract.py"
    assert (candidate / source_path).read_bytes() == (original / source_path).read_bytes().replace(
        b'GENERIC_PRODUCER_BRANCH = "costflow-unsigned-generic-v6"',
        b'GENERIC_PRODUCER_BRANCH = "costflow-unsigned-generic-v7"', 1)
    native_path = "scripts/fixed_signing_runtime/release_signing_preflight.py"
    before = ast.parse((original / native_path).read_bytes())
    after = ast.parse((candidate / native_path).read_bytes())
    def routes(tree):
        return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                and isinstance(n.value, str) and n.value.startswith("refs/tags/costflow-signing-fixed-")}

    assert routes(after) == routes(before) - {"refs/tags/costflow-signing-fixed-v7"} | {"refs/tags/costflow-signing-fixed-v8"}
    assert len(routes(after)) == len(routes(before))
    old_workflow = yaml.safe_load((original / ".github/workflows/cloud-signing-fixed.yml").read_text())
    workflow = yaml.safe_load((candidate / ".github/workflows/cloud-signing-fixed.yml").read_text())
    assert workflow["jobs"]["sign"]["if"].startswith("false &&")
    assert workflow["permissions"] == old_workflow["permissions"]
    assert modules["policy"]["execution_enabled"] is False
    assert all(value is False for value in modules["policy"]["authorizations"].values())
    for path in ["scripts/cloud_fixed_signing.py", "scripts/Get-CostFlowFixedSigningMetadata.ps1",
                 "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1", native_path]:
        assert (candidate / path).read_bytes() == (original / path).read_bytes().replace(
            b"costflow-signing-fixed-v7", b"costflow-signing-fixed-v8", 1)
    for path in ["scripts/cloud_fixed_signing_authority.json", "scripts/cloud_fixed_signing_runtime.py",
                 "scripts/fixed_signing_runtime/Invoke-PreparedSigning.ps1",
                 "scripts/fixed_signing_runtime/cloud_signing_policy.json",
                 "scripts/fixed_signing_runtime/source-map.json"]:
        assert (candidate / path).read_bytes() == (original / path).read_bytes()

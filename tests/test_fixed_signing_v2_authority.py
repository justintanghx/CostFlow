"""Complete published37 overlay + real authority calls in a fresh interpreter.

No mocked validator, API, signing/store/key operation or installed ref write.
Fixture Git identity and owner permission are explicitly offline test data.
"""

import ast
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts import build_fixed_signing_installation as carrier
from scripts import install_fixed_signing_entry as installer

ROOT = Path(__file__).resolve().parents[1]
BASE = "342cceef9f95af6931d72b0d06793fbddd5f4448"
PROPOSAL = ROOT / "docs/signing-owner-approval/fixed-result-v2-update-complete-20261004"


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args], timeout=30,
        env={**os.environ, "GIT_AUTHOR_DATE": "2026-10-04T00:00:00Z",
             "GIT_COMMITTER_DATE": "2026-10-04T00:00:00Z"}
    ).decode().strip()


@pytest.fixture(scope="module")
def complete_candidate(tmp_path_factory):
    root = tmp_path_factory.mktemp("complete-v2")
    candidate = root / "candidate"
    candidate.mkdir()
    files = {
        name: subprocess.check_output(["git", "-C", str(ROOT), "show", BASE + ":" + name])
        for name in sorted(carrier.FILES)
    }
    files[carrier.WORKFLOW] = subprocess.check_output([
        "git", "-C", str(ROOT), "show",
        BASE + ":scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml"])
    policy = json.loads(files["scripts/cloud_fixed_signing_policy.json"])
    policy["execution_enabled"] = True
    policy["authorizations"] = dict.fromkeys(policy["authorizations"], True)
    files["scripts/cloud_fixed_signing_policy.json"] = installer.encoded(policy)
    # Reconstruct the entire saved carrier, not individual test/sample files.
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    manifest = json.loads((PROPOSAL / "proposed-complete-overlay-manifest.json").read_bytes())
    assert hashlib.sha256(raw.getvalue()).hexdigest() == manifest["baseline_candidate_archive_sha256"]
    for name, data in files.items():
        path = candidate / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (candidate / "README.md").write_bytes(b"unrelated owner file preserved\n")
    git(candidate, "init", "-q")
    git(candidate, "add", "--all")
    git(candidate, "-c", "user.name=Offline fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "saved complete v1 fixture")
    patch = PROPOSAL / manifest["patch"]["path"]
    assert hashlib.sha256(patch.read_bytes()).hexdigest() == manifest["patch"]["sha256"]
    git(candidate, "apply", "--check", str(patch))
    git(candidate, "apply", str(patch))
    final = {name: (candidate / name).read_bytes() for name in files}
    assert len(final) == manifest["member_count"] == 37
    assert sum(final[name] != data for name, data in files.items()) == len(manifest["changed_members"]) == 8
    assert len(manifest["candidate_files"]) == 37
    for row in manifest["candidate_files"]:
        data = final[row["path"]]
        assert len(data) == row["bytes"]
        assert hashlib.sha256(data).hexdigest() == row["sha256"]
        assert installer.object_id("blob", data) == row["git_blob"]
    assert (candidate / "README.md").read_bytes() == b"unrelated owner file preserved\n"
    # Recovery companion is tracked fixture data outside the declared installed37;
    # it imports this candidate's actual modules, not the working source modules.
    (candidate / "scripts/cloud_fixed_signing_controller.py").write_bytes(
        (ROOT / "scripts/cloud_fixed_signing_controller.py").read_bytes())
    git(candidate, "add", "--all")
    git(candidate, "-c", "user.name=Offline fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "complete v2 fixture and Recovery companion")
    identity = {"commit": git(candidate, "rev-parse", "HEAD"), "tree": git(candidate, "rev-parse", "HEAD^{tree}")}
    assert not git(candidate, "status", "--porcelain")
    authority, permission, budget, variables = installer.authority(
        final, identity, "6" * 64, "11285802911", hashlib.sha256(raw.getvalue()).hexdigest(), 70)
    runner = root / "runner"
    api = runner / "costflow-fixed-api"
    api.mkdir(parents=True)
    request = {
        "build_run_id": "37156911118", "artifact_id": "11285802911",
        "source_commit": "550d14fbfb4d90867b66c639fff75237c456020d",
        "artifact_sha256": "05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0",
        "manifest_sha256": "5ca3e1b8258f26d84eba90874357388a3b61845095440060095d6852c1c13eaf",
        "inventory_sha256": "bc4f03f17f74a4c34139088652bb62ef193c8277aec305044a3a9a434be07c3b",
    }
    for name, value in {"authority": authority, "native-permission": permission,
                        "zero-spend-allocation": budget, "request": request}.items():
        (api / (name + ".json")).write_bytes(installer.encoded(value))
    env = os.environ.copy()
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "COSTFLOW_FIXED_SOURCE_READ_TOKEN",
                 "COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64",
                 "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    env.update(GITHUB_ACTIONS="true", RUNNER_OS="Windows", RUNNER_ENVIRONMENT="github-hosted",
               GITHUB_JOB="sign", GITHUB_REPOSITORY=installer.REPO, GITHUB_EVENT_NAME="workflow_dispatch",
               GITHUB_ACTOR="justintanghx", GITHUB_TRIGGERING_ACTOR="justintanghx", GITHUB_RUN_ATTEMPT="1",
               GITHUB_RUN_ID="991234",
               GITHUB_WORKFLOW_SHA=identity["commit"], APPROVED_WORKFLOW_SHA=identity["commit"],
               GITHUB_REF="refs/tags/costflow-signing-fixed-v2", RUNNER_TEMP=str(runner),
               APPROVED_FIXED_AUTHORIZATION_BATCH=authority["authorization_batch"],
               APPROVED_FIXED_AUTHORITY_SHA256=variables[installer.VARIABLES[2]])
    return candidate, runner, env, final, manifest


def test_complete_candidate_real_controller_runtime_permission_preflight(complete_candidate):
    candidate, runner, env, _, manifest = complete_candidate
    code = r'''
import copy,hashlib,json,os
from pathlib import Path
from scripts import cloud_fixed_signing_controller as controller
from scripts import cloud_fixed_signing_runtime as runtime
api=Path(os.environ['RUNNER_TEMP'])/'costflow-fixed-api'
policy_path=Path('scripts/cloud_fixed_signing_policy.json')
policy=runtime.load(policy_path);sha=runtime.gate._sha256(policy_path)
request=runtime.load(api/'request.json');authority=runtime.load(api/'authority.json')
permission=runtime.load(api/'native-permission.json');budget=runtime.load(api/'zero-spend-allocation.json')
permission_sha=runtime.gate._sha256(api/'native-permission.json')
assert permission['implementation']==authority['implementation']==runtime.git_identity(Path.cwd())
assert permission_sha==authority['native_rehearsal_authorization_sha256']==authority['approval_template']['signing']['native_rehearsal_sha256']
assert runtime.gate._sha256(api/'zero-spend-allocation.json')==authority['approval_template']['signing']['zero_spend_sha256']
assert permission['aggregate_seconds']==2100 and permission['signing_seconds']==1800 and permission['duplicate_seconds']==300
assert budget['allocation_weighted_minutes']==70 and budget['max_incremental_usd']==0 and permission['native_qualified'] is False
context=runtime.environment_context()
# These are exactly the validators used by local's install-plan precheck, the
# actual workflow authority CLI, and native shared preflight; none is mocked.
controller.validate_authority(request,policy,authority,sha)
runtime.check_authority(policy,authority,context,sha)
profile=runtime.load(runtime.RUNTIME/'cloud_signing_policy.json',runtime.INPUT_POLICY_SHA)
approval={**authority['approval_template'],'implementation':authority['implementation']}
runtime.gate.verify_owner_authority(profile,approval,context,expected_ref='refs/tags/costflow-signing-fixed-v2')
rejected=[]
def reject(name,call):
 try: call()
 except Exception as e:
  rejected.append({'case':name,'code':getattr(e,'code',type(e).__name__)})
 else: raise AssertionError('accepted '+name)
for route in ['refs/tags/costflow-signing-fixed-v3','refs/tags/costflow-signing-fixed-v2-other','refs/heads/costflow-signing-fixed-v2']:
 reject(route,lambda route=route:runtime.gate.verify_owner_authority(profile,approval,{**context,'ref':route},expected_ref=route))
reject('v1 context with v2 expected',lambda:runtime.gate.verify_owner_authority(profile,approval,{**context,'ref':'refs/tags/costflow-signing-fixed-v1'},expected_ref='refs/tags/costflow-signing-fixed-v2'))
reject('v2 context with v1 expected',lambda:runtime.gate.verify_owner_authority(profile,approval,context,expected_ref='refs/tags/costflow-signing-fixed-v1'))
# Existing exact v1 route remains usable by its own preserved implementation.
runtime.gate.verify_owner_authority(profile,approval,{**context,'ref':'refs/tags/costflow-signing-fixed-v1'},expected_ref='refs/tags/costflow-signing-fixed-v1')
for key,value in [('policy_sha256','f'*64),('workflow_sha','f'*40)]:
 bad=copy.deepcopy(authority);bad[key]=value
 reject(key,lambda bad=bad:controller.validate_authority(request,policy,bad,sha))
bad=copy.deepcopy(policy);bad['ref']='costflow-signing-fixed-v1'
reject('v1 policy with v2 controller',lambda:controller.validate_authority(request,bad,authority,hashlib.sha256(controller.fixed.encoded(bad)).hexdigest()))
for key,value in [('attempt',2),('actor','another-owner'),('implementation',{'commit':'e'*40,'tree':'f'*40})]:
 reject('context '+key,lambda key=key,value=value:runtime.check_authority(policy,authority,{**context,key:value},sha))
limits=authority['approval_template']['limits']
assert limits['upload_bytes']==251658240 and limits['retention_days']==1 and limits['job_minutes']==30
result={'full37_verified':True,'real_git_fixture_identity':authority['implementation'],'controller_validate_authority':True,'runtime_check_authority':True,'shared_verify_owner_authority':True,'permission_and_budget_hash_binding':True,'policy_sha256':sha,'authority_sha256':runtime.gate._sha256(api/'authority.json'),'native_permission_sha256':permission_sha,'zero_spend_sha256':runtime.gate._sha256(api/'zero-spend-allocation.json'),'rejected':rejected,'native_execution_performed':False,'github_calls':0,'batch_is_synthetic_test_data':True}
(api.parent/'authority-preflight-receipt.json').write_text(json.dumps(result,sort_keys=True,indent=2)+'\n')
print(json.dumps(result))
'''
    result = subprocess.run([sys.executable, "-B", "-c", code], cwd=candidate, env=env,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)
    assert len(receipt["rejected"]) == 11
    for script in ("scripts/cloud_fixed_signing_runtime.py", "scripts/fixed_signing_runtime/cloud_internal_signing.py"):
        actual = subprocess.run([sys.executable, "-B", script, "authority"], cwd=candidate, env=env,
                                capture_output=True, text=True, timeout=30, check=False)
        assert actual.returncode == 0, actual.stdout + actual.stderr
        assert json.loads(actual.stdout)["fixed_request_authority_consistent"] is True
        for ref in ("refs/tags/costflow-signing-fixed-v1", "refs/tags/costflow-signing-fixed-v3"):
            rejected = subprocess.run([sys.executable, "-B", script, "authority"], cwd=candidate,
                                      env={**env, "GITHUB_REF": ref}, capture_output=True, text=True,
                                      timeout=30, check=False)
            assert rejected.returncode == 2
    workflow = yaml.safe_load((candidate / carrier.WORKFLOW).read_text())
    assert "refs/tags/costflow-signing-fixed-v2" in workflow["jobs"]["sign"]["if"]
    assert workflow["jobs"]["sign"]["timeout-minutes"] == 30
    assert workflow["on"] == yaml.safe_load((ROOT / "scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml").read_text())["on"]
    source_map = json.loads((candidate / "scripts/fixed_signing_runtime/source-map.json").read_bytes())
    for name in ("Invoke-CostFlowCurrentUserRoot.ps1", "release_signing_preflight.py"):
        assert source_map["files"][name]["adapted_sha256"] == hashlib.sha256(
            (candidate / "scripts/fixed_signing_runtime" / name).read_bytes()).hexdigest()
    assert manifest["limits"]["upload_bytes"] == 251658240
    receipt.update(actual_authority_clis_passed=2, actual_authority_clis_wrong_ref_rejections=4,
                   complete_manifest_sha256=hashlib.sha256(
                       (PROPOSAL / "proposed-complete-overlay-manifest.json").read_bytes()).hexdigest(),
                   exact_overlay_sha256=manifest["patch"]["sha256"])
    (runner / "authority-preflight-receipt.json").write_bytes(installer.encoded(receipt))
    print(json.dumps(receipt))


def test_complete_candidate_root_preflight_uses_v2_without_native_handoff(complete_candidate):
    candidate, runner, env, _, _ = complete_candidate
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell7 required for full Root wrapper early preflight")
    authority = json.loads((runner / "costflow-fixed-api/authority.json").read_bytes())
    approval = {**authority["approval_template"], "enabled": True, "implementation": authority["implementation"]}
    path = runner / "root-preflight-approval.json"
    path.write_bytes(installer.encoded(approval))
    env = env.copy()
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(runner / child)
    script = candidate / "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"
    # A debugger breakpoint observes the full, unmodified script immediately
    # after its actual hosted/ref guard, then stops before the leaf handoff and
    # before any native call. Sanitized catch output intentionally hides errors.
    line = next(index for index, text in enumerate(script.read_text().splitlines(), 1)
                if "if ($approved.enabled" in text)
    probe = runner / "root-context-probe.ps1"
    probe.write_text("param($Script,$Approval,$ApprovalSha256,$Line)\n"
                     "Set-PSBreakpoint -Script $Script -Line ([int]$Line) -Action {"
                     "[Console]::WriteLine('FIXED_ROOT_CONTEXT_ACCEPTED');"
                     "throw 'TEST_STOP_BEFORE_NATIVE'} | Out-Null\n"
                     "& $Script -Mode Sign -Approval $Approval -ApprovalSha256 $ApprovalSha256\n"
                     "exit $LASTEXITCODE\n")
    command = [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(probe),
               "-Script", str(script), "-Approval", str(path), "-ApprovalSha256",
               installer.sha256(path.read_bytes()), "-Line", str(line)]
    result = subprocess.run(command, cwd=candidate, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "FIXED_ROOT_CONTEXT_ACCEPTED" in result.stdout
    assert "Public root stage: compile adapter begin" not in result.stdout
    for ref in ("refs/tags/costflow-signing-fixed-v1", "refs/tags/costflow-signing-fixed-v3"):
        result = subprocess.run(command, cwd=candidate, env={**env, "GITHUB_REF": ref},
                                capture_output=True, text=True, timeout=30)
        assert result.returncode != 0 and "FIXED_ROOT_CONTEXT_ACCEPTED" not in result.stdout
    receipt = {"full_unmodified_root_wrapper_process": True, "v2_hosted_ref_guard_accepted": True,
               "v1_and_v3_contexts_rejected": True, "stopped_before_private_handoff_and_native_calls": True,
               "offline_guard_test_with_hosted_environment_fields": True, "windows_native_qualified": False,
               "root_wrapper_sha256": hashlib.sha256(script.read_bytes()).hexdigest()}
    (runner / "root-route-preflight-receipt.json").write_bytes(installer.encoded(receipt))


def test_native_preflight_change_is_only_added_exact_v2_route():
    name = "scripts/fixed_signing_runtime/release_signing_preflight.py"
    base = subprocess.check_output(["git", "-C", str(ROOT), "show", "e0dee31d:" + name])
    actual = (ROOT / name).read_bytes()
    assert actual == base.replace(b'"refs/tags/costflow-signing-fixed-v1"}',
                                  b'"refs/tags/costflow-signing-fixed-v1",\n                             "refs/tags/costflow-signing-fixed-v2"}', 1)
    old_nodes = ast.parse(base).body
    new_nodes = ast.parse(actual).body
    for old, new in zip(old_nodes, new_nodes, strict=True):
        if isinstance(old, ast.FunctionDef) and old.name == "verify_owner_authority":
            # The entire remaining authority/custody/trust validation is identical.
            assert ast.dump(ast.Module(body=old.body[2:], type_ignores=[])) == ast.dump(
                ast.Module(body=new.body[2:], type_ignores=[]))
        else:
            assert ast.dump(old) == ast.dump(new)

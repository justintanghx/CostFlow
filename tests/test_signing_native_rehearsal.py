"""Offline approval/disabled-workflow contracts and compiler checks, no crypto."""
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import release_signing_preflight as signing

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts/Invoke-SigningNativeRehearsal.ps1"


@pytest.fixture
def bound_approval(tmp_path):
    approval = json.loads((ROOT / "scripts/cloud_signing_native_approval.json").read_text())
    approval["enabled"] = True
    approval["implementation"] = {"commit": "1" * 40, "tree": "2" * 40}
    approval["phases"] = dict.fromkeys(("control_flow", "process_local", "persisted"), True)
    approval["zero_spend"] = {"approved": True, "evidence_sha256": "3" * 64}
    for name in signing.NATIVE_REHEARSAL_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"OFFLINE public source fixture: " + name.encode())
        approval["files"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    context = {
        "repository": signing.REPOSITORY, "event": "push", "actor": "justintanghx",
        "triggering_actor": "justintanghx", "attempt": 1, "job": "native_ownership_rehearsal",
        "ref": "refs/heads/cloud/signing-native-ownership-activation-v2", "workflow_sha": "4" * 40,
        "activation_sha": "4" * 40, "hosted": "github-hosted", "os": "Windows",
        "push": {"created": True, "deleted": False, "forced": False, "before": "0" * 40, "after": "4" * 40},
        "implementation": copy.deepcopy(approval["implementation"]),
    }
    return approval, context, tmp_path


def test_consistency_does_not_authenticate_spend_or_qualify_signing(bound_approval):
    result = signing.verify_native_rehearsal(*bound_approval)
    assert result["native_rehearsal_approval_consistent"] is True
    assert result["external_spend_evidence_authenticated"] is False
    for name, value in signing._disabled().items():
        assert result[name] is value


@pytest.mark.parametrize(("name", "value"), [
    ("enabled", False), ("enabled", 1), ("repository", "owner/signing"), ("owner", "someone"),
    ("job", "sign"), ("runner", "windows-latest"), ("runner", "self-hosted"),
    ("max_minutes", 16), ("max_minutes", True), ("schema", "costflow.signing_approval.v1"),
    ("implementation", {"commit": "1" * 40, "tree": ""}), ("implementation", {}),
    ("files", {}), ("phases", {"control_flow": True, "process_local": True, "persisted": False}),
    ("phases", {"control_flow": True, "process_local": True, "persisted": 1}),
    ("zero_spend", {"approved": False, "evidence_sha256": "3" * 64}),
    ("zero_spend", {"approved": True, "evidence_sha256": ""}),
    ("zero_spend", {"approved": True, "evidence_sha256": "3" * 64, "extra": True}),
])
def test_approval_requires_exact_bounded_action(bound_approval, name, value):
    approval, context, root = bound_approval
    approval[name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("repository", "attacker/CostFlow"), ("event", "pull_request"), ("event", "workflow_dispatch"),
    ("actor", "someone"), ("triggering_actor", "someone"), ("attempt", 2), ("attempt", True),
    ("job", "other"), ("ref", "refs/heads/main"), ("workflow_sha", "5" * 40),
    ("activation_sha", "5" * 40), ("workflow_sha", ""), ("hosted", "self-hosted"),
    ("os", "Linux"), ("implementation", {"commit": "5" * 40, "tree": "2" * 40}),
])
def test_context_rejects_local_untrusted_rerun_or_unapproved_code(bound_approval, name, value):
    approval, context, root = bound_approval
    context[name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("created", False), ("created", 1), ("deleted", True), ("deleted", 0),
    ("forced", True), ("forced", 0), ("before", "1" * 40), ("before", ""),
    ("after", "5" * 40), ("after", ""),
])
def test_activation_accepts_only_first_nonforce_branch_push(bound_approval, name, value):
    approval, context, root = bound_approval
    context["push"][name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("event", "workflow_dispatch"), ("ref", "refs/heads/main"), ("new_branch_only", False),
    ("max_runs", 2), ("max_runs", True), ("max_attempts", 2),
    ("allow_ref_recreation", True), ("main_change", True),
])
def test_owner_scope_forbids_main_changes_repeat_runs_and_ref_recreation(bound_approval, name, value):
    approval, context, root = bound_approval
    approval["activation"][name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize("ref", ["refs/heads/prep/signing-native-rehearsal",
                                "refs/heads/prep/signing-native-activation-packet",
                                "refs/heads/prep/signing-native-activation-v2",
                                "refs/heads/cloud/signing-native-ownership-activation", "refs/tags/test"])
def test_ordinary_prep_refs_and_tags_never_authorize_native_mutation(bound_approval, ref):
    approval, context, root = bound_approval
    context["ref"] = ref
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize(("name", "value"), [
    ("provider", "hardware"), ("store", "LocalMachine/Root"), ("rsa_bits", 4096),
    ("validity_hours", 2), ("validity_hours", True), ("max_simultaneous_named_keys", 3),
    ("max_simultaneous_my_leaves", 3), ("containers", ["user-existing-key"]),
    ("leaves", ["CN=CostFlow Code Signing"]), ("cleanup", "lookup deletion"),
])
def test_exact_test_objects_and_cleanup_scope(bound_approval, name, value):
    approval, context, root = bound_approval
    approval["objects"][name] = value
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


@pytest.mark.parametrize("name", sorted(signing.NATIVE_REHEARSAL_FILES))
def test_every_executable_source_is_hash_bound(bound_approval, name):
    approval, context, root = bound_approval
    (root / name).write_bytes(b"changed public source")
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


def test_link_source_and_extra_unapproved_file_rejected(bound_approval):
    approval, context, root = bound_approval
    name = "scripts/Invoke-SigningNativeRehearsal.ps1"
    path = root / name
    target = root / "public-reference.txt"
    path.rename(target)
    path.symlink_to(target)
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)
    approval["files"]["scripts/other.ps1"] = "1" * 64
    with pytest.raises(signing.PreparationError):
        signing.verify_native_rehearsal(approval, context, root)


def test_cli_consistency_readback_and_disabled_template(bound_approval, capsys):
    approval, context, root = bound_approval
    approval_path, context_path = root / "approval.json", root / "context.json"
    approval_path.write_text(json.dumps(approval))
    context_path.write_text(json.dumps(context))
    args = ["native-rehearsal", "--approval", str(approval_path), "--approval-sha256",
            signing._sha256(approval_path), "--context", str(context_path), "--artifact-root", str(root)]
    assert signing.main(args) == 0
    assert json.loads(capsys.readouterr().out)["native_verification_performed"] is False
    approval_path.write_text((ROOT / "scripts/cloud_signing_native_approval.json").read_text())
    args[4] = signing._sha256(approval_path)
    assert signing.main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["native_verification_performed"] is False
    assert result["signing_allowed"] is False


def test_duplicate_and_malformed_approval_fail_closed(bound_approval, capsys):
    _, context, root = bound_approval
    approval_path, context_path = root / "approval.json", root / "context.json"
    context_path.write_text(json.dumps(context))
    for raw in ('{"enabled":true,"enabled":false}', '{"implementation":null}', '{broken'):
        approval_path.write_text(raw)
        assert signing.main(["native-rehearsal", "--approval", str(approval_path), "--approval-sha256",
            signing._sha256(approval_path), "--context", str(context_path), "--artifact-root", str(root)]) == 2
        assert json.loads(capsys.readouterr().out)["native_verification_performed"] is False


def test_workflow_is_one_disabled_initial_push_standard_hosted_job():
    path = ROOT / ".github/workflows/cloud-signing-native-rehearsal.yml"
    source = path.read_text()
    workflow = yaml.safe_load(source)
    assert workflow["on"] == {"push": {"branches": ["cloud/signing-native-ownership-activation-v2"]}}
    assert "workflow_dispatch" not in source and "inputs." not in source
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"native_ownership_rehearsal"}
    job = workflow["jobs"]["native_ownership_rehearsal"]
    assert job["if"].startswith("false &&")
    for guard in ("github.event.created == true", "github.event.deleted == false",
                  "github.event.forced == false", "github.run_attempt == 1",
                  "github.workflow_sha == github.sha", "github.event.after == github.sha",
                  "github.event.before == '" + "0" * 40 + "'"):
        assert guard in job["if"]
    assert job["runs-on"] == "windows-2025" and job["timeout-minutes"] == 15
    assert all(job["env"][name] == "" for name in (
        "FROZEN_PROBE_SHA", "FROZEN_PROBE_TREE", "FROZEN_APPROVAL_SHA256"))
    assert "secrets." not in source and "environment:" not in source
    assert "upload-artifact" not in source and "download-artifact" not in source
    assert "pull_request" not in source and "costflow-signing-native-mocks" in source
    for step in job["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"actions/(checkout|setup-python)@[0-9a-f]{40}", step["uses"])
        if step.get("uses", "").startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False
    runs = [step.get("run", "") for step in job["steps"]]
    assert "-ValidateOnly" in runs[4] and "prepared_signing_ownership.ps1" in runs[5]
    assert "-Confirmation 'REHEARSE ONLY TWO SYNTHETIC CURRENTUSER TEST IDENTITIES'" in runs[6]


def test_probe_preserves_phase_ownership_and_never_signs_an_artifact():
    source = PROBE.read_text()
    assert source.index("native-rehearsal `") < source.index("Add-Type -TypeDefinition")
    assert source.index("if ($ValidateOnly)") < source.index("Add-Type -TypeDefinition")
    assert "--artifact-root $root" in source and "--root $root" not in source
    assert "HEAD^{tree}" in source and "status --porcelain --untracked-files=all" in source
    assert "$env:GITHUB_EVENT_PATH" in source and "push = $push" in source
    assert "APPROVED_WORKFLOW_SHA" not in source
    assert "OpenExistingOnly" in source and "PublicSnapshot($store, $true)" in source
    assert "CertSaveStore" not in source and "signtool" not in source.lower()
    assert "LocalMachine" not in source and "TrustedPublisher" not in source
    assert "Remove-Item" not in source and "File.Delete" not in source
    assert "CryptographicOperations.ZeroMemory(PrivateBlob)" in source
    assert "CngKey.Create(CngAlgorithm.Rsa,null,parameters)" in source
    assert "key=output" in source and "certificate=output" in source
    assert "handle=store; store=IntPtr.Zero; try { clean=CertCloseStore(handle,2)" in source
    assert "mode==\"policy_failure\" ? 7" in source and "mode==\"finalize_failure\" ? 7" in source
    assert "AddScript({" in source and "$pipeline.Stop()" in source
    assert "abrupt_termination_proved = $false" in source and "release_qualified = $false" in source


@pytest.mark.parametrize("case", ["stop_terminal_throw", "dispose_throw", "cleanup_throw",
                                 "stop_live_throw", "receipt_throw", "live_shared_inputs"])
def test_actual_finally_blocks_with_only_powershell_doubles(tmp_path, case):
    """Execute extracted finally blocks; never execute probe body/native types."""
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell required for offline finally-block checks")
    script = tmp_path / "finally-only.ps1"
    script.write_text("""param([string]$Probe,[string]$Case)
$ErrorActionPreference='Stop'
$tokens=$null; $errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($Probe,[ref]$tokens,[ref]$errors)
if($errors.Count){ throw 'AST rejected' }
$script:counts=@{cleanup=0; dispose=0; fixture=0; store=0}
$script:mode=$Case
$pipelineFailure=$false; $terminationConfirmed=$true; $unconfirmedLiveSession=$false
$session=[pscustomobject]@{}
$session | Add-Member ScriptMethod Cleanup {
    $script:counts.cleanup++
    if($script:mode -ceq 'cleanup_throw' -and $script:counts.cleanup -eq 1){ throw 'synthetic cleanup error' }
}
$state=if($Case -ceq 'stop_live_throw'){ [Management.Automation.PSInvocationState]::Running } else { [Management.Automation.PSInvocationState]::Stopped }
$pipeline=[pscustomobject]@{InvocationStateInfo=[pscustomobject]@{State=$state}}
$pipeline | Add-Member ScriptMethod Stop { if($script:mode.StartsWith('stop_')){ throw 'synthetic stop error' } }
$pipeline | Add-Member ScriptMethod Dispose { $script:counts.dispose++; if($script:mode -ceq 'dispose_throw'){ throw 'synthetic dispose error' } }
$receipt=@{stage='cleanup_readback'; preflight_absence_confirmed=$false; live_session_cleanup_unverified=$false; persisted_cases=@()}
if($Case -cin @('receipt_throw','live_shared_inputs')) {
    $collision=$session
    $collision | Add-Member ScriptMethod Receipt { param($a,$b,$c,$d) throw 'synthetic receipt error' }
    $fixtures=[pscustomobject]@{}
    $fixtures | Add-Member ScriptMethod Dispose { $script:counts.fixture++ }
    $store=[pscustomobject]@{}
    $store | Add-Member ScriptMethod Dispose { $script:counts.store++ }
    $unconfirmedLiveSession=$Case -ceq 'live_shared_inputs'
    $node=$ast.Find({param($n) $n -is [Management.Automation.Language.TryStatementAst] -and $n.Finally -and $n.Finally.Extent.Text.Contains('$receipt.live_session_cleanup_unverified')},$true).Finally
} else {
    $node=$ast.Find({param($n) $n -is [Management.Automation.Language.TryStatementAst] -and $n.Finally -and $n.Finally.Extent.Text.Contains('$terminationConfirmed') -and $n.Finally.Extent.Text.Contains('$session.Cleanup()')},$true).Finally
}
if(-not $node){ throw 'Actual finally block missing' }
$text=$node.Extent.Text
$failed=$false
try { . ([scriptblock]::Create($text.Substring(1,$text.Length-2))) } catch { $failed=$true }
@{counts=$script:counts; failed=$failed; pipeline_failure=$pipelineFailure; terminal=$terminationConfirmed;
  live=$unconfirmedLiveSession; receipt=$receipt} | ConvertTo-Json -Depth 6 -Compress
""")
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    reply = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
        str(script), "-Probe", str(PROBE), "-Case", case],
        capture_output=True, text=True, timeout=60, env=env, check=False)
    assert reply.returncode == 0, reply.stdout + reply.stderr
    result = json.loads(reply.stdout)
    if case == "stop_live_throw":
        assert result["live"] and not result["terminal"] and result["pipeline_failure"]
        assert result["counts"]["cleanup"] == result["counts"]["dispose"] == 0
    elif case == "live_shared_inputs":
        assert result["counts"] == dict.fromkeys(("cleanup", "dispose", "fixture", "store"), 0)
        assert result["receipt"]["live_session_cleanup_unverified"] is True
        assert result["receipt"]["stage"] == "failed_live_session_cleanup_unverified"
    elif case == "receipt_throw":
        assert result["counts"]["cleanup"] == 2
        assert result["counts"]["fixture"] == result["counts"]["store"] == 1
        assert result["receipt"]["stage"] == "failed_fixture_cleanup"
    else:
        assert result["counts"]["cleanup"] == 2 and result["counts"]["dispose"] == 1
        assert result["failed"] == (case == "cleanup_throw")
        assert result["pipeline_failure"] == (case != "cleanup_throw")


def test_powershell_ast_and_embedded_native_probe_compile_only(tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell required for AST/C# compiler-only check")
    helper = (ROOT / "scripts/Invoke-PreparedSigning.ps1").read_text()
    probe = PROBE.read_text()
    owner_code = re.search(r"\$namedKeyCode = @'\r?\n(.*?)\r?\n'@", helper, re.S).group(1)
    probe_code = re.search(r"\$probeCode = @'\r?\n(.*?)\r?\n'@", probe, re.S).group(1)
    csharp = tmp_path / "public-compiler-input.cs"
    csharp.write_text(owner_code + "\nnamespace CostFlowNativeRehearsal {\n" + probe_code + "\n}")
    script = tmp_path / "compiler-only.ps1"
    script.write_text("""param([string]$Probe,[string]$Code)
$ErrorActionPreference='Stop'
$tokens=$null; $errors=$null
$null=[Management.Automation.Language.Parser]::ParseFile($Probe,[ref]$tokens,[ref]$errors)
if($errors.Count){ throw 'PowerShell AST rejected' }
Add-Type -TypeDefinition ([IO.File]::ReadAllText($Code))
Write-Output 'compiled only; no constructor or native method invoked'
""")
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
        str(script), "-Probe", str(PROBE), "-Code", str(csharp)],
        capture_output=True, text=True, timeout=60, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "compiled only; no constructor or native method invoked"

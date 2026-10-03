"""Exercise actual public-root ownership with fake stores, including foreign handles."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts import cloud_signing_trust as trust
from scripts import release_signing_preflight as gate
from tests.test_owner_signing_handoff import run_pwsh

ROOT = Path(__file__).resolve().parents[1]


def scope():
    return {"mode": trust.MODE, "root_sha256": trust.ROOT_SHA256, "repository": gate.SIGNING_REPOSITORY,
            "runner": "windows-2025", "location": "CurrentUser", "store": "Root", "max_jobs": 1,
            "max_attempts": 1, "remove_only_new_exact_context": True, "strict_online_revocation": True,
            "native_rehearsal_sha256": "1" * 64}


@pytest.mark.parametrize(("name", "value"), [("location", "LocalMachine"), ("store", "TrustedPublisher"),
    ("runner", "windows-latest"), ("runner", "self-hosted"), ("root_sha256", "2" * 64),
    ("repository", gate.REPOSITORY), ("max_jobs", 2), ("max_attempts", 2), ("max_jobs", True),
    ("strict_online_revocation", False), ("remove_only_new_exact_context", False), ("native_rehearsal_sha256", "")])
def test_scope_cannot_expand_owner_approval(name, value):
    value_scope = scope()
    value_scope[name] = value
    with pytest.raises(gate.PreparationError):
        trust.check_trust_policy(value_scope)


def receipt(preexisting=False):
    return {"schema": "costflow.current_user_root_result.v1", "passed": True, "approval_sha256": "a" * 64,
        "root_sha256": trust.ROOT_SHA256, "scope": "CurrentUser/Root", "mode": "Sign", "preexisting": preexisting,
        "created": not preexisting, "mutation_known": True, "introduced_absent": True, "baseline_preserved": True,
        "store_closed": True, "cleanup_confirmed": True,
        "native_codes": {"add": None, "add_error": None, "delete": False, "delete_error": None} if preexisting else {
            "add": True, "add_error": 0, "delete": True, "delete_error": 0},
        "core_exit_code": 0, "abrupt_termination_proved": False, "release_qualified": False, "promotion_allowed": False}


@pytest.mark.parametrize("preexisting", [False, True])
def test_cleanup_accepts_only_exact_creation_or_preserved_existing_root(preexisting):
    value = {"enabled": True, "signing": {"trust": scope()}}
    result = trust.check_trust_cleanup(value, "a" * 64, receipt(preexisting))
    assert result["temporary_root_cleanup_consistent"] is True
    assert result["receipt_authenticated"] is False and result["promotion_allowed"] is False


@pytest.mark.parametrize(("name", "value"), [("passed", False), ("mutation_known", False),
    ("introduced_absent", False), ("baseline_preserved", False), ("store_closed", False),
    ("cleanup_confirmed", False), ("mode", "Rehearse"), ("root_sha256", "b" * 64),
    ("scope", "LocalMachine/Root"), ("core_exit_code", 2), ("core_exit_code", False),
    ("created", False), ("preexisting", True), ("promotion_allowed", True),
    ("abrupt_termination_proved", True), ("native_codes", {"add": True, "add_error": 0, "delete": False, "delete_error": 0})])
def test_uncertain_cleanup_or_broader_claim_blocks_output(name, value):
    row = copy.deepcopy(receipt())
    row[name] = value
    with pytest.raises(gate.PreparationError):
        trust.check_trust_cleanup({"enabled": True, "signing": {"trust": scope()}}, "a" * 64, row)


def test_actual_native_owner_never_deletes_foreign_root_context(tmp_path):
    code = (ROOT / "scripts/CostFlowCurrentUserRoot.cs").read_text()
    fake = r'''
using System;
using System.Collections.Generic;
using CostFlow.SigningTrust;
public sealed class FakeRoot : IRootApi {
    public readonly string Mode; public bool NewAlive, ForeignAlive=true; public int Adds, Deletes, Reads;
    public FakeRoot(string mode) { Mode=mode; }
    public RootRow[] Snapshot() {
        Reads++; if(Mode=="snapshot_failure" && Reads>1) throw new InvalidOperationException();
        var rows=new List<RootRow>(); rows.Add(new RootRow("foreign","other","99"));
        if(NewAlive || Mode=="preexisting") rows.Add(new RootRow("root","issuer","1"));
        if(Mode=="identity_collision") rows.Add(new RootRow("alias","issuer","1"));
        if(Mode=="baseline_drift" && Reads>1) rows.Add(new RootRow("unexpected","other","88"));
        return rows.ToArray();
    }
    public bool AddNew(byte[] der,out IntPtr ctx,out int error) {
        Adds++; ctx=IntPtr.Zero; error=0;
        if(Mode=="foreign_failure_handle") {ctx=(IntPtr)99;error=7;return false;}
        if(Mode=="success_null") {NewAlive=true;return true;}
        NewAlive=true;ctx=(IntPtr)11;
        if(Mode=="partial_throw") throw new OperationCanceledException();
        if(Mode=="success_error") error=7;
        return true;
    }
    public byte[] ContextDer(IntPtr ctx) { if(Mode=="wrong_returned_der") return new byte[]{4}; if(Mode=="context_failure") throw new InvalidOperationException(); return new byte[]{1,2,3}; }
    public bool DeleteOwnedContext(IntPtr ctx,out int error) {
        Deletes++; error=0; if(ctx==(IntPtr)99) ForeignAlive=false;
        if(ctx!=(IntPtr)11) throw new InvalidOperationException();
        if(Mode=="delete_failure") {error=7;return false;}
        if(Mode=="delete_throw") throw new OperationCanceledException();
        NewAlive=false;return true;
    }
    public bool Close() {return Mode!="close_failure";}
}
'''
    cases = ["success", "preexisting", "identity_collision", "foreign_failure_handle", "success_null",
             "partial_throw", "success_error", "wrong_returned_der", "context_failure", "delete_failure",
             "delete_throw", "close_failure", "baseline_drift", "snapshot_failure"]
    fake = fake.replace("using System;\n", "").replace("using System.Collections.Generic;\n", "").replace("using CostFlow.SigningTrust;\n", "")
    script = "$ErrorActionPreference='Stop'\nAdd-Type -TypeDefinition @'\nusing CostFlow.SigningTrust;\n" + code + fake + "\n'@\n"
    script += "$rows=@{}\nforeach($mode in ('" + "','".join(cases) + "')){\n"
    script += "$api=[FakeRoot]::new($mode);$owner=[CostFlow.SigningTrust.OwnedRoot]::new($api,[CostFlow.SigningTrust.RootRow]::new('root','issuer','1'),[byte[]](1,2,3));$acquired=$false\ntry{$owner.Acquire();$acquired=$true}catch{}finally{$owner.Cleanup();$owner.Cleanup()}\n"
    script += "$rows[$mode]=@{acquired=$acquired;cleanup=$owner.CleanupConfirmed;foreign=$api.ForeignAlive;deletes=$api.Deletes;adds=$api.Adds;new_alive=$api.NewAlive}\n}\n$rows|ConvertTo-Json -Depth 5 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result["success"] == {"acquired": True, "cleanup": True, "foreign": True, "deletes": 1, "adds": 1, "new_alive": False}
    assert result["preexisting"] == {"acquired": True, "cleanup": True, "foreign": True, "deletes": 0, "adds": 0, "new_alive": False}
    assert result["identity_collision"]["adds"] == result["identity_collision"]["deletes"] == 0
    for name in cases:
        assert result[name]["foreign"] is True
        assert result[name]["deletes"] <= 1
    for name in cases[3:]:
        assert result[name]["cleanup"] is False
    for name in ("foreign_failure_handle", "success_null", "partial_throw", "success_error", "wrong_returned_der", "context_failure"):
        assert result[name]["deletes"] == 0


def test_adapter_ast_is_valid_and_no_machine_trust_or_key_api(tmp_path):
    helper = ROOT / "scripts/Invoke-CostFlowCurrentUserRoot.ps1"
    path = str(helper).replace("'", "''")
    result = run_pwsh(f"$tokens=$null;$errors=$null;[void][Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$tokens,[ref]$errors);@{{errors=@($errors).Count}}|ConvertTo-Json -Compress", tmp_path)
    assert result["errors"] == 0
    text = helper.read_text()
    assert "CostFlowCurrentUserRoot.cs" in text and "release.ps1" in text and "SignPrepared" in text
    assert "Import-PfxCertificate" not in text and "Export-PfxCertificate" not in text and "NoCheck" not in text
    assert "actions/runs?branch=$branch&per_page=2" in text and "$history.total_count -ne 1" in text
    assert "NoExport" not in text  # ownership of private keys remains in the existing qualified signer
    assert "$owner.Cleanup()" in text and "abrupt_termination_proved=$false" in text


def test_owner_file_size_receipt_never_contains_pfx_or_password():
    # Public metadata contracts carry only fingerprints, quantities and booleans.
    result = json.dumps(receipt())
    assert "PFX_B64" not in result and "PASSWORD" not in result


def test_actual_initial_receipt_is_persisted_and_cannot_qualify_cleanup(tmp_path):
    path = str(ROOT / "scripts/Invoke-CostFlowCurrentUserRoot.ps1").replace("'", "''")
    output = str(tmp_path / "negative.json").replace("'", "''")
    script = f"$ErrorActionPreference='Stop';$ast=[Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$null,[ref]$null);$function=$ast.Find({{param($node)$node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq 'Write-PublicRootReceipt'}},$true);. ([scriptblock]::Create($function.Extent.Text));$owner=$null;$passed=$false;$coreExit=-1;$ApprovalSha256=('a'*64);$rootHash='{trust.ROOT_SHA256}';$Mode='Rehearse';$output=[IO.File]::Open('{output}',[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);try{{Write-PublicRootReceipt}}finally{{$output.Dispose()}};Get-Content -Raw '{output}'"
    result = run_pwsh(script, tmp_path)
    assert result["passed"] is result["mutation_known"] is result["cleanup_confirmed"] is False
    assert result["native_codes"]["add"] is None and result["core_exit_code"] == -1
    with pytest.raises(gate.PreparationError):
        trust.check_root_receipt(result, "a" * 64, mode="Rehearse")


def test_empty_root_readback_is_rejected_before_artifact_upload(tmp_path):
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-signing-root-rehearsal.yml").read_text())
    block = next(row["run"] for row in workflow["jobs"]["root_rehearsal"]["steps"] if row.get("id") == "result")
    (tmp_path / "costflow-root-rehearsal.json").write_bytes(b"")
    path = str(tmp_path).replace("'", "''")
    script = f"$ErrorActionPreference='Stop';$env:RUNNER_TEMP='{path}';$env:GITHUB_OUTPUT='{path}/public-output';$rejected=$false;try{{\n{block}\n}}catch{{$rejected=$true}};@{{rejected=$rejected;ready_written=(Test-Path -LiteralPath $env:GITHUB_OUTPUT)}}|ConvertTo-Json -Compress"
    result = run_pwsh(script, tmp_path)
    assert result == {"rejected": True, "ready_written": False}


@pytest.mark.parametrize("workflow_name", ["cloud-signing-prepared.yml", "cloud-signing-root-rehearsal.yml"])
def test_trusted_workflow_shell_blocks_parse_before_native_allocation(tmp_path, workflow_name):
    import re

    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows" / workflow_name).read_text())
    job = next(iter(workflow["jobs"].values()))
    assert len(workflow["jobs"]) == 1 and job["if"].startswith("false &&")
    checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert ".gitattributes" in checkout["with"]["sparse-checkout"].splitlines()
    blocks = [re.sub(r"\$\{\{[^}]+\}\}", "C:/github/workspace", step["run"]) for step in job["steps"] if "run" in step]
    path = tmp_path / "public-blocks.json"
    path.write_text(json.dumps(blocks))
    literal = str(path).replace("'", "''")
    script = f"$blocks=Get-Content -LiteralPath '{literal}' -Raw|ConvertFrom-Json;$count=0;foreach($block in $blocks){{$t=$null;$e=$null;[void][Management.Automation.Language.Parser]::ParseInput($block,[ref]$t,[ref]$e);if(@($e).Count -ne 0){{throw 'Invalid public workflow shell'}};$count++}};@{{count=$count}}|ConvertTo-Json -Compress"
    result = run_pwsh(script, tmp_path)
    assert result["count"] == len(blocks)
    if "root-rehearsal" in workflow_name:
        assert "secrets." not in json.dumps(workflow)
        assert job["timeout-minutes"] == 10



def internal_scope():
    value = scope()
    value["mode"] = trust.INTERNAL_MODE
    value.pop("strict_online_revocation")
    value.update(trust.INTERNAL_VERIFICATION)
    return value


def test_internal_policy_is_distinct_and_preserves_owned_root_cleanup():
    value = internal_scope()
    trust.check_trust_policy(value)
    trust.check_trust_cleanup({"enabled": True, "signing": {"trust": value}}, "a" * 64, receipt())
    for name, bad in [("publisher_revocation", "online"), ("publisher_revocation_qualified", True), ("timestamp_authority_revocation", "not-checked"), ("public_release_allowed", True), ("system_revocation_settings_changed", True), ("store", "TrustedPublisher"), ("location", "LocalMachine")]:
        changed = copy.deepcopy(value)
        changed[name] = bad
        with pytest.raises(gate.PreparationError):
            trust.check_trust_policy(changed)


def test_internal_native_contract_never_infers_revocation_or_public_reputation():
    value = {"mode": "internal-disposable-test-v1", **trust.INTERNAL_VERIFICATION,
             "publisher_chain_valid": True, "leaf_identity_valid": True,
             "code_signing_eku_valid": True, "certificate_constraints_valid": True,
             "current_validity_valid": True, "cms_signature_valid": True,
             "pe_content_digest_valid": True, "authenticode": "Valid", "signtool_exit_code": 0,
             "rfc3161_sha256_imprint_valid": True, "timestamp_signature_valid": True,
             "timestamp_eku_valid": True, "timestamp_chain_valid": True,
             "timestamp_time_binding_valid": True, "timestamp_authority_revocation_qualified": True,
             "public_smartscreen_reputation_qualified": False}
    trust.check_internal_verification(value)
    for name in value:
        changed = copy.deepcopy(value)
        changed[name] = not changed[name] if isinstance(changed[name], bool) else "different"
        with pytest.raises(gate.PreparationError):
            trust.check_internal_verification(changed)



def test_actual_shared_signer_chain_policy_changes_only_internal_publisher_call(tmp_path):
    path = str(ROOT / "scripts/Invoke-PreparedSigning.ps1").replace("'", "''")
    script = f"$t=$null;$e=$null;$ast=[Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$t,[ref]$e);if(@($e).Count -ne 0){{throw 'Invalid signer AST'}};$function=$ast.Find({{param($node)$node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq 'Set-NativeChainPolicy'}},$true);Invoke-Expression $function.Extent.Text;$rows=@();foreach($mode in @($false,$true)){{foreach($purpose in @('1.3.6.1.5.5.7.3.3','1.3.6.1.5.5.7.3.8')){{$internalTest=$mode;$chain=[Security.Cryptography.X509Certificates.X509Chain]::new();try{{Set-NativeChainPolicy $chain $purpose ([DateTime]::UtcNow);$rows+=@{{internal=$mode;purpose=$purpose;revocation=[string]$chain.ChainPolicy.RevocationMode;flags=[string]$chain.ChainPolicy.VerificationFlags;no_download=$chain.ChainPolicy.DisableCertificateDownloads;eku=$chain.ChainPolicy.ApplicationPolicy[0].Value}}}}finally{{$chain.Dispose()}}}}}};@{{rows=$rows}}|ConvertTo-Json -Depth 5 -Compress"
    result = run_pwsh(script, tmp_path)
    for row in result["rows"]:
        publisher_internal = row["internal"] and row["purpose"] == "1.3.6.1.5.5.7.3.3"
        assert row["revocation"] == ("NoCheck" if publisher_internal else "Online")
        assert row["no_download"] is publisher_internal
        assert row["flags"] == "NoFlag" and row["eku"] == row["purpose"]
    source = (ROOT / "scripts/Invoke-PreparedSigning.ps1").read_text()
    assert source.index("$internalTest = $approved.signing.trust") > source.index("Check-Python (@('approval')")
    assert "Timestamp validity binding rejected" in source and "Timestamp EKU rejected" in source
    assert "cloud_signing_readback.v2" in source and "publisher_revocation_qualified=$false" in source
    assert "Set-ItemProperty" not in source and "Certutil" not in source

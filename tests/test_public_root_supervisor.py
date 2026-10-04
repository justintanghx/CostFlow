"""Actual public supervisor with synthetic child processes; no Windows stores."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from scripts.cloud_signing_trust import check_root_receipt
from scripts.release_signing_preflight import PreparationError
from tests.test_owner_signing_handoff import run_pwsh

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/Invoke-BoundedPublicRootRehearsal.ps1"


def functions(*names):
    path = str(HELPER).replace("'", "''")
    text = (
        f"$ast=[Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$null,[ref]$null)\n"
    )
    for name in names:
        text += f"$function=$ast.Find({{param($node)$node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq '{name}'}},$true);. ([scriptblock]::Create($function.Extent.Text))\n"
    return text


@pytest.mark.parametrize(
    "case", ["success", "stage_hang", "total_cap", "failed_child", "invalid_stage"]
)
def test_actual_supervisor_caps_each_stage_and_total_without_warning_input(tmp_path, case):
    child = tmp_path / "public_child.py"
    code = "import sys,time\nprint('Public root stage: preflight begin',flush=True)\n"
    if case == "stage_hang":
        code += (
            "print('Public root stage: add exact public root begin',flush=True)\ntime.sleep(5)\n"
        )
    elif case == "total_cap":
        code += "for _ in range(20):\n print('Public root stage: snapshot begin',flush=True)\n time.sleep(.4)\n"
    elif case == "failed_child":
        code += "sys.exit(2)\n"
    elif case == "invalid_stage":
        code += "print('Public root stage: unknown warning approval',flush=True)\ntime.sleep(5)\n"
    else:
        code += "print('Public root stage: close store returned',flush=True)\n"
    child.write_text(code)
    script = "$ErrorActionPreference='Stop'\n" + functions("Wait-PublicRootChild")
    script += f"$start=[Diagnostics.ProcessStartInfo]::new();$start.FileName='{sys.executable}';$start.ArgumentList.Add('{child}');$start.UseShellExecute=$false;$start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true;$start.RedirectStandardInput=$true;$p=[Diagnostics.Process]::new();$p.StartInfo=$start;[void]$p.Start();$p.StandardInput.Close();$console=[Console]::Out;$captured=[IO.StringWriter]::new();[Console]::SetOut($captured);$clock=[Diagnostics.Stopwatch]::StartNew();$r=$null;$rejected=$false;try{{$r=Wait-PublicRootChild $p -StageSeconds 1 -TotalSeconds 2}}catch{{$rejected=$true}}finally{{if(-not $p.HasExited){{$p.Kill($true);[void]$p.WaitForExit(5000)}};[Console]::SetOut($console);$p.Dispose()}};@{{result=$r;rejected=$rejected;seconds=$clock.Elapsed.TotalSeconds;observations=$captured.ToString()}}|ConvertTo-Json -Depth 5 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result["seconds"] < 4
    if case == "invalid_stage":
        assert result["rejected"] is True
        return
    assert result["rejected"] is False
    assert result["result"]["timed_out"] is (case in {"stage_hang", "total_cap"})
    if case == "success":
        assert (
            result["result"]["exit_code"] == 0
            and result["result"]["stage"] == "close store returned"
        )
    if case == "stage_hang":
        assert result["result"]["stage"] == "add exact public root begin"
        assert "timeout at observed stage: add exact public root begin" in result["observations"]
    if case == "failed_child":
        assert result["result"]["exit_code"] == 2


def test_timeout_overwrites_only_owned_result_with_negative_readback(tmp_path):
    output = tmp_path / "negative.json"
    output.write_bytes(b"")
    script = "$ErrorActionPreference='Stop'\n" + functions("Write-UnqualifiedRootResult")
    script += f"$ResultPath='{output}';$ApprovalSha256=('a'*64);Write-UnqualifiedRootResult;Get-Content -Raw '{output}'"
    result = run_pwsh(script, tmp_path)
    assert result["passed"] is result["mutation_known"] is result["cleanup_confirmed"] is False
    with pytest.raises(PreparationError):
        check_root_receipt(result, "a" * 64, mode="Rehearse")


def test_supervisor_ast_and_frozen_public_scope(tmp_path):
    script = f"$t=$null;$e=$null;[void][Management.Automation.Language.Parser]::ParseFile('{HELPER}',[ref]$t,[ref]$e);@{{errors=@($e).Count}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path)["errors"] == 0
    text = HELPER.read_text()
    assert "[int]$StageSeconds=60,[int]$TotalSeconds=180" in text
    assert "$child.StandardInput.Close()" in text and "'-Mode',$Mode" in text
    assert (
        "Import-PfxCertificate" not in text
        and "SendKeys" not in text
        and "Set-ItemProperty" not in text
    )
    assert "$ownedResultPath=$true" in text and "if (-not $passed -and $ownedResultPath)" in text
    assert "LocalMachine" not in text


@pytest.mark.parametrize('owned', [False, True])
def test_actual_supervisor_forwards_start_identity_and_typed_owned_context_proof(tmp_path, owned):
    child = tmp_path / 'owned_child.py'
    marker = json.dumps({'owned': owned, 'root_sha256': '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'})
    child.write_text("import time\ntime.sleep(.2)\nprint('Public root stage: snapshot complete',flush=True)\n"
        + f"print('Public root owned cleanup: {marker}',flush=True)\n"
        + ("print('Public root stage: delete captured context begin',flush=True)\n" if owned else '')
        + "print('Public root stage: close store returned',flush=True)\ntime.sleep(.2)\n")
    script = "$ErrorActionPreference='Stop';" + functions('Wait-PublicRootChild', 'Read-PublicRootOwnedCleanup', 'Write-PublicRootControl')
    script += f"$start=[Diagnostics.ProcessStartInfo]::new();$start.FileName='{sys.executable}';$start.ArgumentList.Add('{child}');$start.UseShellExecute=$false;$start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true;$p=[Diagnostics.Process]::new();$p.StartInfo=$start;[void]$p.Start();$console=[Console]::Out;$captured=[IO.StringWriter]::new();[Console]::SetOut($captured);try{{$r=Wait-PublicRootChild $p -DiagnosticDirectory '{tmp_path}'}}finally{{[Console]::SetOut($console);if(-not $p.HasExited){{$p.Kill($true);[void]$p.WaitForExit(5000)}};$p.Dispose()}};@{{result=$r;control=(Get-Content -Raw '{tmp_path / 'control.json'}'|ConvertFrom-Json);stages=$captured.ToString()}}|ConvertTo-Json -Depth 5 -Compress"
    actual = run_pwsh(script, tmp_path)
    assert actual['result']['owned_cleanup'] is owned
    assert actual['control']['owned_cleanup'] is owned
    assert actual['control']['importer_started_ticks'] == actual['result']['importer_started_ticks'] > 0
    assert actual['control']['importer_pid'] == actual['result']['child_pid']
    assert ('delete captured context begin' in actual['stages']) is owned


def test_signing_child_is_only_process_receiving_synthetic_secret_environment(tmp_path):
    text = HELPER.read_text()
    capture = text[text.index('$encoded=$env:COSTFLOW_SIGNING_LEAF_PFX_B64;'):text.index('$child=$null;$observer=$null;')]
    observer = text[text.index('$observeStart=[Diagnostics.ProcessStartInfo]'):text.index('$observer=[Diagnostics.Process]::new();')]
    child = text[text.index('$start=[Diagnostics.ProcessStartInfo]'):text.index('$child=[Diagnostics.Process]::new();')]
    script = "$ErrorActionPreference='Stop';$env:COSTFLOW_SIGNING_LEAF_PFX_B64='synthetic-marker';$env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD='synthetic-marker';"
    script += capture
    script += f"$Mode='Sign';$PublicRoot='public.cer';$diagnosticDirectory='{tmp_path}';$Approval='public.json';$ApprovalSha256=('a'*64);$Version='2.4.7-rc.1';$PolicySha256=('b'*64);$InputRoot='unsigned';$OutputRoot='signed';$ResultPath='root.json';"
    for code in (observer, child):
        script += code.replace('$PSScriptRoot', "'" + str(ROOT / 'scripts') + "'")
    script += r"""
@{observer_has_pfx=$observeStart.Environment.ContainsKey('COSTFLOW_SIGNING_LEAF_PFX_B64');
 observer_has_password=$observeStart.Environment.ContainsKey('COSTFLOW_SIGNING_LEAF_PFX_PASSWORD');
 observer_has_token=$observeStart.Environment.ContainsKey('GITHUB_TOKEN');
 signer_has_pfx=$start.Environment['COSTFLOW_SIGNING_LEAF_PFX_B64'] -ceq 'synthetic-marker';
 signer_has_password=$start.Environment['COSTFLOW_SIGNING_LEAF_PFX_PASSWORD'] -ceq 'synthetic-marker';
 cleared_globals=(-not (Test-Path env:COSTFLOW_SIGNING_LEAF_PFX_B64) -and -not (Test-Path env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD));
 cleared_locals=($null -eq $encoded -and $null -eq $password);
 secrets_in_argv=(@($start.ArgumentList|Where-Object{$_ -ceq 'synthetic-marker'}).Count -gt 0)
}|ConvertTo-Json -Compress
"""
    assert run_pwsh(script, tmp_path) == {'observer_has_pfx': False, 'observer_has_password': False,
        'observer_has_token': False, 'signer_has_pfx': True, 'signer_has_password': True,
        'cleared_globals': True, 'cleared_locals': True, 'secrets_in_argv': False}


def test_signing_failure_receipt_cannot_be_mislabelled_as_rehearsal(tmp_path):
    output = tmp_path / 'negative-sign.json'
    script = '$ErrorActionPreference="Stop";' + functions('Write-UnqualifiedRootResult')
    script += f"$ResultPath='{output}';$ApprovalSha256=('a'*64);Write-UnqualifiedRootResult -ResultMode Sign;Get-Content -Raw '{output}'"
    result = run_pwsh(script, tmp_path)
    assert result['mode'] == 'Sign' and result['cleanup_confirmed'] is False
    with pytest.raises(PreparationError):
        check_root_receipt(result, 'a' * 64, mode='Sign')


@pytest.mark.parametrize('case', ['sign_returns', 'sign_hangs', 'root_still_bounded', 'sign_without_scope'])
def test_existing_supervisor_extends_only_explicit_prepared_signing_stage(tmp_path, case):
    child = tmp_path / 'sign-stage.py'
    stage = 'add exact public root begin' if case == 'root_still_bounded' else 'prepared signing begin'
    sleep = 3 if case == 'sign_hangs' else 1.25
    child.write_text("import time\nprint('Public root stage: " + stage + "',flush=True)\ntime.sleep(" + str(sleep) + ")\nprint('Public root stage: close store returned',flush=True)\n")
    scoped = 0 if case == 'sign_without_scope' else 2
    script = '$ErrorActionPreference="Stop";' + functions('Wait-PublicRootChild')
    script += f"$start=[Diagnostics.ProcessStartInfo]::new();$start.FileName='{sys.executable}';$start.ArgumentList.Add('{child}');$start.UseShellExecute=$false;$start.RedirectStandardOutput=$true;$start.RedirectStandardError=$true;$p=[Diagnostics.Process]::new();$p.StartInfo=$start;[void]$p.Start();$capture=[IO.StringWriter]::new();$console=[Console]::Out;[Console]::SetOut($capture);$rejected=$false;$r=$null;try{{$r=Wait-PublicRootChild $p -StageSeconds 1 -TotalSeconds 4 -SigningSeconds {scoped}}}catch{{$rejected=$true}}finally{{if(-not $p.HasExited){{$p.Kill($true);[void]$p.WaitForExit(5000)}};$p.Dispose();[Console]::SetOut($console)}};@{{rejected=$rejected;result=$r}}|ConvertTo-Json -Depth 5 -Compress"
    value = run_pwsh(script, tmp_path)
    assert value['rejected'] is (case == 'sign_without_scope')
    if not value['rejected']:
        assert value['result']['timed_out'] is (case in {'sign_hangs', 'root_still_bounded'})
        if case == 'sign_returns':
            assert value['result']['exit_code'] == 0 and value['result']['stage'] == 'close store returned'

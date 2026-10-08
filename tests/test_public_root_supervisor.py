"""Actual public supervisor with synthetic child processes; no Windows stores."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from scripts.cloud_signing_trust import check_root_receipt
from scripts.release_signing_preflight import PreparationError
from tests.public_root_runtime import run_pwsh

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
    assert "[ValidateSet('Rehearse','HistoricalUpgrade')][string]$Mode='Rehearse'" in text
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

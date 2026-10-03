"""Compile and exercise pure public evidence guards; never invoke Windows APIs."""
import json
import re
import zipfile
from pathlib import Path

import pytest
import yaml

from tests.test_owner_signing_handoff import run_pwsh
from tests.test_public_root_supervisor import functions

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = ROOT / 'scripts/Observe-PublicRootDialog.ps1'
NATIVE = ROOT / 'scripts/CostFlowPublicRootObserver.cs'


def observer_function(name):
    return (f"$a=[Management.Automation.Language.Parser]::ParseFile('{OBSERVER}',[ref]$null,[ref]$null);"
        f"$f=$a.Find({{param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq '{name}'}},$true);"
        ". ([scriptblock]::Create($f.Extent.Text));")


def test_observer_and_all_workflow_blocks_parse_and_native_compiles_without_calls(tmp_path):
    workflow = yaml.safe_load((ROOT / '.github/workflows/cloud-signing-root-rehearsal.yml').read_text())
    blocks = [step['run'].replace('${{ github.workspace }}', 'D:/a/CostFlow/CostFlow')
              for step in workflow['jobs']['root_rehearsal']['steps'] if 'run' in step]
    source = tmp_path / 'blocks.json'
    source.write_text(json.dumps(blocks))
    script = f"$ErrorActionPreference='Stop';$count=0;foreach($path in @('{OBSERVER}','{ROOT / 'scripts/Invoke-BoundedPublicRootRehearsal.ps1'}','{ROOT / 'scripts/Invoke-CostFlowCurrentUserRoot.ps1'}')){{$t=$null;$e=$null;[void][Management.Automation.Language.Parser]::ParseFile($path,[ref]$t,[ref]$e);if(@($e).Count){{throw 'PARSE_FAILED'}};$count++}};foreach($block in (Get-Content -Raw '{source}'|ConvertFrom-Json)){{$t=$null;$e=$null;[void][Management.Automation.Language.Parser]::ParseInput($block,[ref]$t,[ref]$e);if(@($e).Count){{throw 'BLOCK_PARSE_FAILED'}};$count++}};Add-Type -Path '{NATIVE}';@{{parsed=$count;native_compiled=$true}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path) == {'parsed': 6, 'native_compiled': True}
    assert workflow['on']['push']['branches'] == ['cloud/signing-root-rehearsal-activation-v3']
    job = workflow['jobs']['root_rehearsal']
    assert job['if'].startswith('false &&') and job['timeout-minutes'] == 10
    assert all(value == '' for key, value in job['env'].items() if key.startswith('FROZEN_'))
    assert job['steps'][-1]['with']['retention-days'] == 1


def test_native_imports_only_read_ui_process_identity_and_owned_handle_cleanup():
    code = NATIVE.read_text()
    imports = set(re.findall(r'extern\s+\w+\s+(\w+)\(', code))
    assert imports == {'EnumWindows', 'EnumChildWindows', 'GetClassNameW', 'GetWindowThreadProcessId',
        'GetWindow', 'IsWindowVisible', 'GetWindowLongW', 'SendMessageTimeoutW', 'GetProcessWindowStation',
        'GetThreadDesktop', 'OpenInputDesktop', 'CloseDesktop', 'GetUserObjectInformationW',
        'GetCurrentThreadId', 'OpenProcess', 'OpenProcessToken', 'CloseHandle', 'GetWindowRect', 'PrintWindow'}
    assert 'SendMessageTimeoutW(hwnd,0x000D,(UIntPtr)1025,value,3,50' in code
    assert 'OpenInputDesktop(0,false,1)' in code and 'OpenProcess(0x1000,false,pid)' in code
    assert 'OpenProcessToken(process,8,out token)' in code
    assert 'DllImportSearchPath.System32' in code
    combined = code + OBSERVER.read_text()
    assert not any(word in combined for word in ['SendInput', 'PostMessage', 'SwitchDesktop',
        'SetThreadDesktop', 'AdjustTokenPrivileges', 'CertOpenStore', 'UNPROTECTED_FLAG', 'BM_CLICK'])


@pytest.mark.parametrize('change', ['valid', 'subject', 'hash', 'sid', 'session', 'unknown_sid'])
def test_only_exact_public_ca_same_user_session_dialog_can_be_exported(tmp_path, change):
    sha1 = 'A' * 40
    subject = 'Other' if change == 'subject' else 'CostFlowInternalCA'
    fingerprint = 'B' * 40 if change == 'hash' else ' '.join(sha1[i:i+2] for i in range(0, 40, 2))
    sid = '' if change == 'unknown_sid' else ('S-1-5-99' if change == 'sid' else 'S-1-5-21')
    session = 2 if change == 'session' else 1
    script = observer_function('Test-ExactPublicRootDialog')
    script += f"@{{accepted=(Test-ExactPublicRootDialog @('{subject}','{fingerprint}','Yes','No') '{sha1}' ('C'*64) '{sid}' 'S-1-5-21' {session} 1)}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path)['accepted'] is (change == 'valid')


@pytest.mark.parametrize('change', ['valid', 'pid', 'extra', 'bad_sid', 'control_character', 'cap'])
def test_importer_context_is_pid_bound_and_does_not_export_unreviewed_fields(tmp_path, change):
    value = {'pid': 123, 'tid': 456, 'sid': 'S-1-5-21', 'session': 1,
             'window_station': 'WinSta0', 'thread_desktop': 'Default'}
    if change == 'pid':
        value['pid'] = 124
    elif change == 'extra':
        value['private_sentinel'] = 'PRIVATE_SENTINEL'
    elif change == 'bad_sid':
        value['sid'] = 'PRIVATE_SENTINEL'
    elif change == 'control_character':
        value['thread_desktop'] = '\nPRIVATE_SENTINEL'
    elif change == 'cap':
        value['thread_desktop'] = 'X' * 2000
    path = tmp_path / 'context.json'
    path.write_text(json.dumps(value))
    script = functions('Read-PublicRootContext')
    script += f"$ok=$false;try{{$v=Read-PublicRootContext (Get-Content -Raw '{path}') 123;$ok=$true}}catch{{}};@{{accepted=$ok}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path)['accepted'] is (change == 'valid')


def test_real_diagnostic_zip_has_only_bounded_public_members_and_all_read_back(tmp_path):
    result = tmp_path / 'result.json'
    result.write_text('{"passed":false}')
    (tmp_path / 'supervisor.json').write_text('{"wrapper_exit_code":2}')
    (tmp_path / 'observation.json').write_text('{"readonly":true}')
    (tmp_path / 'private.txt').write_text('PRIVATE_SENTINEL')
    script = functions('Write-PublicRootDiagnosticZip')
    script += f"$ResultPath='{result}';Write-PublicRootDiagnosticZip '{tmp_path}';@{{passed=$true}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path)['passed']
    with zipfile.ZipFile(tmp_path / 'evidence.zip') as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {'costflow-root-rehearsal.json', 'supervisor.json', 'observation.json'}
        assert not any(b'PRIVATE_' in archive.read(name) for name in archive.namelist())
    assert (tmp_path / 'evidence.zip').stat().st_size <= 131072


def test_public_member_caps_reserve_both_screenshots_without_raising_total():
    assert 8192 + 4096 + 3 * 32768 + 2048 < 131072
    text = OBSERVER.read_text()
    assert '$controls.Count -lt 16' in text and '$state.candidates.Count -lt 2' in text
    assert '$clock.Elapsed.TotalSeconds -lt 220' in text
    supervisor = (ROOT / 'scripts/Invoke-BoundedPublicRootRehearsal.ps1').read_text()
    assert "$observeStart.Environment.Remove('GITHUB_TOKEN')" in supervisor
    assert "$readyClock.Elapsed.TotalSeconds -lt 15" in supervisor
    assert '$observer.Kill($true)' in supervisor and '$observer.WaitForExit(5000)' in supervisor


def test_native_return_error_and_cleanup_fields_survive_negative_supervisor_override(tmp_path):
    receipt = {'schema': 'costflow.current_user_root_result.v1', 'mode': 'Rehearse',
        'scope': 'CurrentUser/Root', 'approval_sha256': 'a' * 64,
        'root_sha256': '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9',
        **{name: False for name in ('passed', 'preexisting', 'created', 'mutation_known',
            'introduced_absent', 'baseline_preserved', 'store_closed', 'cleanup_confirmed')},
        'native_codes': {'add': False, 'add_error': 5, 'delete': False, 'delete_error': None},
        'core_exit_code': 2, 'unexpected_private_field': 'PRIVATE_SENTINEL'}
    path = tmp_path / 'receipt.json'
    path.write_text(json.dumps(receipt))
    script = functions('Read-PublicRootPartialReceipt', 'Write-UnqualifiedRootResult')
    script += f"$ResultPath='{path}';$ApprovalSha256=('a'*64);$partial=Read-PublicRootPartialReceipt;Write-UnqualifiedRootResult 2;@{{partial=$partial;final=(Get-Content -Raw '{path}'|ConvertFrom-Json)}}|ConvertTo-Json -Depth 6 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['partial']['native_codes']['add_error'] == 5
    assert result['partial']['core_exit_code'] == result['final']['core_exit_code'] == 2
    assert not result['final']['cleanup_confirmed'] and not result['final']['passed']
    assert 'PRIVATE_' not in json.dumps(result)

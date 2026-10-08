"""Compile and exercise pure public evidence guards; never invoke Windows APIs."""
import json
import re
import zipfile
from pathlib import Path

import pytest
import yaml

from tests.public_root_runtime import run_pwsh
from tests.test_public_root_supervisor import functions

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = ROOT / 'scripts/Observe-PublicRootDialog.ps1'
NATIVE = ROOT / 'scripts/CostFlowPublicRootObserver.cs'
FAKE_NATIVE = r'''
using System;
namespace CostFlow.PublicRootObservation {
public static class Native {
    public static string[] Classes, Texts;
    public static bool ReadOnly, Password;
    public static int Calls, FailIndex=-1;
    public sealed class TextRead {public string Value;public bool Success;public int Error;public bool CharacterCapReached;}
    public static IntPtr[] Windows(IntPtr unused) {
        var values=new IntPtr[Classes.Length];for(int i=0;i<values.Length;i++)values[i]=(IntPtr)(i+1);return values;
    }
    public static string ClassName(IntPtr h) {return Classes[h.ToInt32()-1];}
    public static bool ReadOnlyEdit(IntPtr h) {return ReadOnly;}
    public static bool PasswordEdit(IntPtr h) {return Password;}
    public static TextRead ReadText(IntPtr h) {
        Calls++;int i=h.ToInt32()-1;bool ok=i!=FailIndex;
        return new TextRead {Value=ok?Texts[i]:"",Success=ok,Error=ok?0:1460,CharacterCapReached=ok && Texts[i].Length>=1024};
    }
}}
'''


def observer_function(*names):
    script = f"$a=[Management.Automation.Language.Parser]::ParseFile('{OBSERVER}',[ref]$null,[ref]$null);"
    for name in names:
        script += (f"$f=$a.Find({{param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq '{name}'}},$true);"
            ". ([scriptblock]::Create($f.Extent.Text));")
    return script


def test_observer_and_all_workflow_blocks_parse_and_native_compiles_without_calls(tmp_path):
    workflow = yaml.safe_load((ROOT / '.github/workflows/cloud-signing-root-rehearsal.yml').read_text())
    blocks = [step['run'].replace('${{ github.workspace }}', 'D:/a/CostFlow/CostFlow')
              for step in workflow['jobs']['root_rehearsal']['steps'] if 'run' in step]
    source = tmp_path / 'blocks.json'
    source.write_text(json.dumps(blocks))
    script = f"$ErrorActionPreference='Stop';$count=0;foreach($path in @('{OBSERVER}','{ROOT / 'scripts/Invoke-BoundedPublicRootRehearsal.ps1'}','{ROOT / 'scripts/Invoke-CostFlowCurrentUserRoot.ps1'}','{ROOT / 'scripts/PublicRootConfirmation.ps1'}')){{$t=$null;$e=$null;[void][Management.Automation.Language.Parser]::ParseFile($path,[ref]$t,[ref]$e);if(@($e).Count){{throw 'PARSE_FAILED'}};$count++}};foreach($block in (Get-Content -Raw '{source}'|ConvertFrom-Json)){{$t=$null;$e=$null;[void][Management.Automation.Language.Parser]::ParseInput($block,[ref]$t,[ref]$e);if(@($e).Count){{throw 'BLOCK_PARSE_FAILED'}};$count++}};Add-Type -Path @('{NATIVE}','{ROOT / 'scripts/CostFlowPublicRootConfirmation.cs'}');@{{parsed=$count;native_compiled=$true}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path) == {'parsed': 7, 'native_compiled': True}
    assert workflow['on']['push']['branches'] == ['cloud/signing-root-rehearsal-activation-v7']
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


@pytest.mark.parametrize('algorithm,case', [('sha1', 'upper'), ('sha1', 'lower'), ('sha256', 'upper'), ('sha256', 'lower')])
def test_both_real_der_fingerprints_match_in_either_case(tmp_path, algorithm, case):
    script = observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch')
    script += f"$id=Get-PublicRootIdentity ([IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}'));"
    script += f"$id.sha1=$id.sha1.ToLowerInvariant();$id.sha256=$id.sha256.ToLowerInvariant();$text=$id.{algorithm}.To{case.title()}Invariant();"
    script += "$text=($text -split '(..)'|Where-Object {$_}) -join ' : ';@{identity=$id;match=(Get-PublicRootDialogMatch @($id.common_name,$text,'Yes','No') $id)}|ConvertTo-Json -Depth 5 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['identity']['common_name'] == 'CostFlow Internal CA'
    assert result['identity']['subject'] == 'CN=CostFlow Internal CA, O=CostFlow, C=CN'
    assert result['match']['exact_public_ca'] is True
    assert result['match'][algorithm] is True and result['match']['reasons'] == []


@pytest.mark.parametrize('case', ['old_invented_cn', 'other_cn', 'wrong_hash', 'empty_text'])
def test_failed_public_identity_match_retains_each_predicate_and_reason(tmp_path, case):
    script = observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch')
    script += f"$id=Get-PublicRootIdentity ([IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}'));"
    texts = {'old_invented_cn': "@('CostFlowInternalCA',$id.sha256)", 'other_cn': "@('Other CA',$id.sha1)",
        'wrong_hash': "@($id.common_name,('F'*64))", 'empty_text': '@()'}[case]
    script += f"Get-PublicRootDialogMatch {texts} $id|ConvertTo-Json -Depth 4 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['exact_public_ca'] is False
    assert result['common_name'] is (case == 'wrong_hash')
    assert result['sha1'] is (case == 'other_cn')
    assert result['sha256'] is (case == 'old_invented_cn')
    assert result['reasons']


@pytest.mark.parametrize('case', ['valid', 'pid', 'tid', 'unknown_tid', 'sid', 'unknown_sid', 'session', 'unknown_session', 'stage', 'class'])
def test_text_observation_scope_requires_exact_importer_thread_user_session_and_add_stage(tmp_path, case):
    value = {'Window': {'pid': 123, 'tid': 456, 'class': '#32770'}, 'ImporterPid': 123, 'NativeTid': 456,
        'CandidateSid': 'S-1-5-21', 'ObserverSid': 'S-1-5-21', 'CandidateSession': 2, 'ObserverSession': 2,
        'Stage': 'add exact public root begin'}
    if case in {'pid', 'tid', 'class'}:
        value['Window'][case if case != 'class' else 'class'] = {'pid': 124, 'tid': 457, 'class': 'Other'}[case]
    elif case == 'unknown_tid':
        value['NativeTid'] = 0
    elif case in {'sid', 'unknown_sid'}:
        value['CandidateSid'] = 'S-1-5-99' if case == 'sid' else ''
    elif case in {'session', 'unknown_session'}:
        value['CandidateSession'] = 3 if case == 'session' else -1
    elif case == 'stage':
        value['Stage'] = 'snapshot begin'
    path = tmp_path / 'scope.json'
    path.write_text(json.dumps(value))
    script = observer_function('Get-PublicRootObservationScope')
    script += f"$v=Get-Content -Raw '{path}'|ConvertFrom-Json -AsHashtable;Get-PublicRootObservationScope @v|ConvertTo-Json -Depth 4 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['allowed'] is (case == 'valid')
    assert bool(result['reasons']) is (case != 'valid')


@pytest.mark.parametrize('case', ['valid', 'wrong_cn', 'wrong_hash', 'writable', 'password', 'readonly_password',
    'unknown_control', 'read_failure', 'text_cap', 'character_cap', 'control_cap', 'enumeration_cap', 'sid', 'tid'])
def test_actual_observation_retains_safe_mismatches_and_blocks_credential_text_before_any_read(tmp_path, case):
    sha256 = '5D4E6BA6D3BB0AC2A39E270874F3EA6A9AFA3239C05CB9D706583B0CBD44E5A9'
    value = {'classes': ['Static', 'Button', 'Edit'], 'texts': ['CostFlow Internal CA', 'Yes', sha256],
        'readonly': True, 'password': False, 'fail': -1}
    if case == 'wrong_cn':
        value['texts'][0] = 'Public unrelated name'
    elif case == 'wrong_hash':
        value['texts'][2] = 'F' * 64
    elif case in {'writable', 'password', 'readonly_password'}:
        value['readonly'] = case == 'readonly_password'
        value['password'] = case != 'writable'
        value['texts'] = ['PRIVATE_SENTINEL'] * 3
    elif case == 'unknown_control':
        value['classes'][2] = 'CredentialWidget'
        value['texts'][2] = 'PRIVATE_SENTINEL'
    elif case == 'read_failure':
        value['fail'] = 0
    elif case == 'text_cap':
        value['texts'][0] = '汉' * 700
    elif case == 'character_cap':
        value['texts'][1] = 'x' * 1024
    elif case in {'control_cap', 'enumeration_cap'}:
        count = 17 if case == 'control_cap' else 32
        value['classes'] = ['Static'] * count
        value['texts'] = ['Public bounded text'] * count
    data = tmp_path / 'controls.json'
    data.write_text(json.dumps(value))
    native = tmp_path / 'fake.cs'
    native.write_text(FAKE_NATIVE)
    script = f"$ErrorActionPreference='Stop';Add-Type -Path '{native}';"
    script += observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch',
        'Get-PublicRootObservationScope', 'Read-PublicRootDialogControls', 'New-PublicRootDialogObservation')
    script += f"$v=Get-Content -Raw '{data}'|ConvertFrom-Json -AsHashtable;[CostFlow.PublicRootObservation.Native]::Classes=$v.classes;[CostFlow.PublicRootObservation.Native]::Texts=$v.texts;[CostFlow.PublicRootObservation.Native]::ReadOnly=$v.readonly;[CostFlow.PublicRootObservation.Native]::Password=$v.password;[CostFlow.PublicRootObservation.Native]::FailIndex=$v.fail;"
    script += f"$id=Get-PublicRootIdentity ([IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}'));"
    sid = 'S-1-5-99' if case == 'sid' else 'S-1-5-21'
    tid = 457 if case == 'tid' else 456
    script += f"$r=New-PublicRootDialogObservation ([IntPtr]123) @{{class='#32770';pid=123;tid={tid}}} 123 456 '{sid}' 'S-1-5-21' 2 2 'add exact public root begin' $id;@{{observation=$r;calls=[CostFlow.PublicRootObservation.Native]::Calls}}|ConvertTo-Json -Depth 10 -Compress"
    result = run_pwsh(script, tmp_path)
    observation = result['observation']
    detail = observation['control_observation']
    assert 'PRIVATE_SENTINEL' not in json.dumps(result)
    assert detail['text_bytes'] <= 2048 and len(detail['controls']) <= 16
    assert observation['screenshot']['eligible'] is (case == 'valid')
    if case in {'writable', 'password', 'readonly_password', 'enumeration_cap', 'sid', 'tid'}:
        assert result['calls'] == 0 and detail['controls'] == []
        assert detail['text_read_allowed'] is False
    else:
        assert result['calls'] > 0 and detail['controls']
    if case in {'wrong_cn', 'wrong_hash'}:
        assert observation['public_ca_match']['exact_public_ca'] is False
        assert any(c['text'] == value['texts'][0] for c in detail['controls'])
        assert observation['screenshot']['reason'] == 'exact_public_ca_not_proved'
    if case == 'read_failure':
        assert detail['controls'][0]['read_succeeded'] is False
        assert detail['controls'][0]['read_error'] == 1460
    if case in {'writable', 'password', 'readonly_password'}:
        assert 'editable_or_password_control' in detail['reasons']
    if case == 'unknown_control':
        assert result['calls'] == 2 and 'unsupported_control_class' in detail['reasons']


def test_failed_matching_is_persisted_before_any_screenshot_and_repeated_samples_replace_the_slot():
    text = OBSERVER.read_text()
    assert 'if(-not (Test-ExactPublicRootDialog' not in text
    assert '$state.candidates[$seen[$key]]=$candidate' in text
    assert text.index('Write-Observation $state # Persist scope') < text.index('if($candidate.screenshot.eligible)')
    assert '$windowPid -ne $targetPid' in text and "$stage -cnotin @('add exact public root begin','delete captured context begin')" in text
    assert 'title=' not in text  # Only reviewed child-control text is requested.


def test_window_teardown_does_not_erase_earlier_safe_text_or_discard_latest_failed_predicates(tmp_path):
    script = observer_function('Merge-PublicRootObservation')
    script += "$old=Merge-PublicRootObservation $null @{at='first';observation_scope=@{allowed=$true};public_ca_match=@{exact_public_ca=$false;common_name=$false;sha256=$true};control_observation=@{controls=@(@{text='Public mismatching name'});reasons=@();text_read_allowed=$true};screenshot=@{eligible=$false}};"
    script += "$current=@{at='last';observation_scope=@{allowed=$false};public_ca_match=@{exact_public_ca=$false;common_name=$false;sha256=$false};control_observation=@{controls=@();reasons=@('observation_scope_not_proved');text_read_allowed=$false};screenshot=@{eligible=$false}};Merge-PublicRootObservation $old $current|ConvertTo-Json -Depth 8 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['control_observation']['controls'][0]['text'] == 'Public mismatching name'
    assert result['safe_text_observed_at'] == 'first' and result['preserved_prior_safe_text'] is True
    assert result['last_read']['at'] == 'last' and not result['last_read']['observation_scope']['allowed']
    assert not result['last_read']['public_ca_match']['sha256']
    assert not result['screenshot']['eligible']


def test_two_largest_bounded_rejected_dialogs_persist_with_structures_and_safe_text_under_json_cap(tmp_path):
    value = {'classes': ['Static'] * 15 + ['Unknown' + '汉' * 55] * 16,
        'texts': ['"\\' * 65] * 15 + ['PRIVATE_SENTINEL'] * 16}
    data = tmp_path / 'controls.json'
    data.write_text(json.dumps(value))
    native = tmp_path / 'fake.cs'
    native.write_text(FAKE_NATIVE)
    script = f"$ErrorActionPreference='Stop';Add-Type -Path '{native}';"
    script += observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch',
        'Get-PublicRootObservationScope', 'Read-PublicRootDialogControls', 'New-PublicRootDialogObservation', 'Merge-PublicRootObservation', 'Write-Observation')
    script += f"$v=Get-Content -Raw '{data}'|ConvertFrom-Json -AsHashtable;[CostFlow.PublicRootObservation.Native]::Classes=$v.classes;[CostFlow.PublicRootObservation.Native]::Texts=$v.texts;"
    script += f"$id=Get-PublicRootIdentity ([IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}'));"
    script += "$r=New-PublicRootDialogObservation ([IntPtr]123) @{class='#32770';pid=123;tid=456} 123 456 'S-1-5-21' 'S-1-5-21' 2 2 'add exact public root begin' $id;$r=Merge-PublicRootObservation $null $r;"
    script += f"$Directory='{tmp_path}';$windows=@(1..16|ForEach-Object {{@{{hwnd=$_;pid=123;tid=456;class=('汉'*63);owner=0}}}});Write-Observation @{{schema='costflow.public_root_ui_observation.v2';public_identity=$id;latest=@{{windows=$windows}};candidates=@($r,$r);consent_sent=$false}};@{{bytes=(Get-Item (Join-Path $Directory 'observation.json')).Length}}|ConvertTo-Json -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['bytes'] <= 32768
    raw = (tmp_path / 'observation.json').read_bytes()
    assert b'PRIVATE_' not in raw
    stored = json.loads(raw)
    for candidate in stored['candidates']:
        assert candidate['public_ca_match']['exact_public_ca'] is False
        assert candidate['control_observation']['controls']
        assert len(candidate['control_observation']['structure']) == 31
        assert candidate['screenshot']['eligible'] is False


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
    assert '$controls.Count -ge 16' in text and '$state.candidates.Count -lt 2' in text
    assert '$textBytes+$bytes -gt 2048' in text
    assert '$observerSeconds=$(if($historical){680}else{220})' in text
    assert '$clock.Elapsed.TotalSeconds -lt $observerSeconds' in text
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
    script += f"$Mode='Rehearse';$historical=$false;$ResultPath='{path}';$ApprovalSha256=('a'*64);$partial=Read-PublicRootPartialReceipt;Write-UnqualifiedRootResult 2;@{{partial=$partial;final=(Get-Content -Raw '{path}'|ConvertFrom-Json)}}|ConvertTo-Json -Depth 6 -Compress"
    result = run_pwsh(script, tmp_path)
    assert result['partial']['native_codes']['add_error'] == 5
    assert result['partial']['core_exit_code'] == result['final']['core_exit_code'] == 2
    assert not result['final']['cleanup_confirmed'] and not result['final']['passed']
    assert 'PRIVATE_' not in json.dumps(result)

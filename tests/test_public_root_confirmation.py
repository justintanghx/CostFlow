"""Exercise exact consent decisions with fake UI APIs; never touch a real store/UI."""
import hashlib
import json
import re
from pathlib import Path

import pytest

from tests.test_owner_signing_handoff import run_pwsh
from tests.test_public_root_observer import FAKE_NATIVE, observer_function
from tests.test_public_root_supervisor import functions

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'scripts/PublicRootConfirmation.ps1'
NATIVE = ROOT / 'scripts/CostFlowPublicRootConfirmation.cs'


def helpers():
    return f". '{HELPER}';"


@pytest.mark.parametrize('change', ['valid', 'disabled', 'unapproved', 'wrong_der', 'wrong_sha1',
    'two_adds', 'two_deletes', 'bool_count', 'extra_field', 'global_mode', 'protection', 'hash', 'store'])
def test_exact_hash_bound_approval_refuses_expanded_authority(tmp_path, change):
    value = json.loads((ROOT / 'scripts/cloud_signing_root_rehearsal_approval.json').read_text())
    value['enabled'] = True
    value['confirmation']['approved'] = True
    value['zero_spend'] = {'approved': True, 'evidence_sha256': 'a' * 64}
    if change == 'disabled':
        value['enabled'] = False
    elif change == 'unapproved':
        value['confirmation']['approved'] = False
    elif change in {'wrong_der', 'wrong_sha1'}:
        value['confirmation']['root_sha256' if change == 'wrong_der' else 'root_sha1'] = 'F' * (64 if change == 'wrong_der' else 40)
    elif change in {'two_adds', 'two_deletes', 'bool_count'}:
        value['confirmation']['max_owned_delete_attempts' if change == 'two_deletes' else 'max_add_attempts'] = True if change == 'bool_count' else 2
    elif change == 'extra_field':
        value['confirmation']['accept_other_warnings'] = True
    elif change == 'global_mode':
        value['confirmation']['mode'] = 'all-yes'
    elif change == 'protection':
        value['confirmation']['preserve_windows_protection'] = False
    elif change == 'store':
        value['trust']['store'] = 'TrustedPublisher'
    path = tmp_path / 'approval.json'
    path.write_text(json.dumps(value))
    sha = hashlib.sha256(path.read_bytes()).hexdigest() if change != 'hash' else 'f' * 64
    script = helpers() + f"$ok=$false;try{{[void](Read-PublicRootConfirmationApproval '{path}' '{sha}');$ok=$true}}catch{{}};@{{accepted=$ok}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path)['accepted'] is (change == 'valid')


def decision_input():
    return {'Candidate': {'stage': 'add exact public root begin',
        'window': {'pid': 123, 'tid': 456}, 'observation_scope': {'allowed': True},
        'public_ca_match': {'sha1': True, 'exact_public_ca': True},
        'control_observation': {'screenshot_safe': True,
            'structure': [{'class': 'Static'}, {'class': 'Button'}, {'class': 'Button'}],
            'controls': [{'class': 'Static', 'text': 'Do you want to install this certificate?'},
                {'class': 'Button', 'text': '&Yes'}, {'class': 'Button', 'text': '&No'}]}},
        'Control': {'stage': 'add exact public root begin', 'importer_pid': 123,
            'native_thread_id': 456, 'importer_started_ticks': 789, 'owned_cleanup': False},
        'Importer': {'alive': True, 'pid': 123, 'started_ticks': 789, 'sid': 'S-1-5-21',
            'session': 2, 'window_station': 'WinSta0', 'thread_desktop': 'Default'},
        'ObserverSid': 'S-1-5-21', 'ObserverSession': 2,
        'Identity': {'sha256': '5D4E6BA6D3BB0AC2A39E270874F3EA6A9AFA3239C05CB9D706583B0CBD44E5A9'}}


@pytest.mark.parametrize('change', ['valid', 'owned_delete', 'unowned_delete', 'preserved_text',
    'pid', 'tid', 'start', 'sid', 'session', 'desktop', 'dead', 'stage', 'scope', 'safe',
    'ca', 'fingerprint', 'question', 'duplicate_yes', 'missing_no', 'extra_button', 'edit', 'der'])
def test_decision_requires_fresh_exact_scope_and_unique_yes_and_independent_owned_delete(tmp_path, change):
    value = decision_input()
    candidate, control, importer = value['Candidate'], value['Control'], value['Importer']
    if change in {'owned_delete', 'unowned_delete'}:
        candidate['stage'] = control['stage'] = 'delete captured context begin'
        control['owned_cleanup'] = change == 'owned_delete'
        candidate['control_observation']['controls'][0]['text'] = 'Do you want to delete this certificate?'
    elif change == 'preserved_text':
        candidate['preserved_prior_safe_text'] = True
    elif change in {'pid', 'tid'}:
        candidate['window'][change] += 1
    elif change == 'start':
        importer['started_ticks'] += 1
    elif change in {'sid', 'session', 'desktop', 'dead'}:
        importer[{'desktop': 'thread_desktop', 'dead': 'alive'}.get(change, change)] = {
            'sid': 'S-1-5-99', 'session': 3, 'desktop': 'Other', 'dead': False}[change]
    elif change == 'stage':
        control['stage'] = 'snapshot begin'
    elif change in {'scope', 'safe', 'ca', 'fingerprint'}:
        target, key = {'scope': ('observation_scope', 'allowed'), 'safe': ('control_observation', 'screenshot_safe'),
            'ca': ('public_ca_match', 'exact_public_ca'), 'fingerprint': ('public_ca_match', 'sha1')}[change]
        candidate[target][key] = False
    elif change == 'question':
        candidate['control_observation']['controls'][0]['text'] = 'Approve unknown warning?'
    elif change in {'duplicate_yes', 'missing_no', 'extra_button'}:
        controls = candidate['control_observation']['controls']
        if change == 'duplicate_yes':
            controls[2]['text'] = 'Yes'
        elif change == 'missing_no':
            controls.pop()
        else:
            controls.append({'class': 'Button', 'text': 'Help'})
    elif change == 'edit':
        candidate['control_observation']['structure'].append({'class': 'Edit'})
    elif change == 'der':
        value['Identity']['sha256'] = 'F' * 64
    path = tmp_path / 'decision.json'
    path.write_text(json.dumps(value))
    script = helpers() + f"$v=Get-Content -Raw '{path}'|ConvertFrom-Json -AsHashtable;Get-PublicRootConfirmationDecision @v|ConvertTo-Json -Depth 5 -Compress"
    actual = run_pwsh(script, tmp_path)
    assert actual['allowed'] is (change in {'valid', 'owned_delete'})
    assert bool(actual['reasons']) is (change not in {'valid', 'owned_delete'})


@pytest.mark.parametrize('case', ['success', 'uncertain', 'native_reject', 'wrong_fingerprint', 'unowned_delete', 'duplicate_yes'])
def test_actual_confirm_function_reserves_once_before_targeted_call_and_never_retries(tmp_path, case):
    native = FAKE_NATIVE.replace('public static string[] Classes, Texts;', '''public static string[] Classes, Texts;
    public static uint Pid;
    public static uint ProcessId(IntPtr h) {return Pid;}
    public static uint ThreadId(IntPtr h) {return 456;}
    public static string ProcessSid(uint p) {return "S-1-5-21";}
    public static string WindowStation() {return "WinSta0";}
    public static string ThreadDesktop(uint t) {return "Default";}''').replace(
        'return Classes[h.ToInt32()-1];', 'return h.ToInt32()==123 ? "#32770" : Classes[h.ToInt32()-1];')
    native += '''
namespace CostFlow.PublicRootConfirmation {public static class Consent {
 public static int Calls; public static bool Attempted=true,Completed=true;
 public sealed class Result {public bool Attempted,MessageCompleted;public int Error;public string Reason;}
 public static Result TryConfirm(System.IntPtr h,uint p,uint t,string s,int session,long started,string stage,bool owned,byte[] der) {
  Calls++;return new Result {Attempted=Attempted,MessageCompleted=Completed,Error=Completed?0:1460,Reason="fake_native"};
 }
}}
'''
    path = tmp_path / 'fake.cs'
    path.write_text(native)
    control = tmp_path / 'control.json'
    script = f"$ErrorActionPreference='Stop';Add-Type -Path '{path}';" + helpers()
    script += observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch',
        'Get-PublicRootObservationScope', 'Read-PublicRootDialogControls', 'New-PublicRootDialogObservation', 'Write-Observation')
    script += f"$Directory='{tmp_path}';$process=[Diagnostics.Process]::GetCurrentProcess();[CostFlow.PublicRootObservation.Native]::Pid=$PID;"
    question = 'Do you want to delete this certificate?' if case == 'unowned_delete' else 'Do you want to install this certificate?'
    sha = 'F' * 40 if case == 'wrong_fingerprint' else '87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4'
    no = 'Yes' if case == 'duplicate_yes' else '&No'
    script += f"[CostFlow.PublicRootObservation.Native]::Classes=@('Static','Static','Button','Button');[CostFlow.PublicRootObservation.Native]::Texts=@('CostFlow Internal CA {sha}','{question}','&Yes','{no}');"
    if case in {'uncertain', 'native_reject'}:
        script += '[CostFlow.PublicRootConfirmation.Consent]::Completed=$false;'
    if case == 'native_reject':
        script += '[CostFlow.PublicRootConfirmation.Consent]::Attempted=$false;'
    stage = 'delete captured context begin' if case == 'unowned_delete' else 'add exact public root begin'
    script += f"@{{importer_pid=$PID;native_thread_id=456;importer_started_ticks=$process.StartTime.ToUniversalTime().Ticks;stage='{stage}';owned_cleanup=$false}}|ConvertTo-Json -Compress|Set-Content '{control}';"
    script += f"$der=[IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}');$id=Get-PublicRootIdentity $der;$state=@{{confirmations=@();consent_sent=$false;confirmation_blocked=$false}};$ledger=@{{}};$errors=0;"
    script += f"for($i=0;$i -lt 2;$i++){{try{{Invoke-PublicRootTargetedConfirmation ([IntPtr]123) '{control}' 'S-1-5-21' $process.SessionId $id $der $state $ledger}}catch{{$errors++}}}};@{{state=$state;errors=$errors;calls=[CostFlow.PublicRootConfirmation.Consent]::Calls;text_reads=[CostFlow.PublicRootObservation.Native]::Calls;ledger=$ledger}}|ConvertTo-Json -Depth 8 -Compress"
    actual = run_pwsh(script, tmp_path)
    if case in {'success', 'uncertain', 'native_reject'}:
        assert actual['calls'] == 1 and actual['ledger'] == {'add': True}
        assert len(actual['state']['confirmations']) == 1
        assert actual['state']['confirmations'][0]['attempt_reserved']
        assert actual['state']['consent_sent'] is (case != 'native_reject')
        assert actual['state']['confirmation_blocked'] is (case != 'success')
    else:
        assert actual['calls'] == 0 and actual['ledger'] == {}
        assert not actual['state']['consent_sent']
        if case == 'unowned_delete':
            assert actual['text_reads'] == 0


@pytest.mark.parametrize('change', ['valid', 'preexisting', 'wrong_der', 'numeric_owned', 'extra'])
def test_cleanup_marker_is_public_exact_typed_and_never_approves_preexisting(tmp_path, change):
    value = {'owned': change != 'preexisting', 'root_sha256': '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'}
    if change == 'wrong_der':
        value['root_sha256'] = 'f' * 64
    elif change == 'numeric_owned':
        value['owned'] = 1
    elif change == 'extra':
        value['private'] = 'PRIVATE_SENTINEL'
    path = tmp_path / 'owned.json'
    path.write_text(json.dumps(value))
    script = functions('Read-PublicRootOwnedCleanup') + f"$ok=$false;$owned=$false;try{{$owned=Read-PublicRootOwnedCleanup (Get-Content -Raw '{path}');$ok=$true}}catch{{}};@{{accepted=$ok;owned=$owned}}|ConvertTo-Json -Compress"
    actual = run_pwsh(script, tmp_path)
    assert actual['accepted'] is (change in {'valid', 'preexisting'})
    assert actual['owned'] is (change == 'valid')


def test_native_has_only_one_targeted_message_and_rechecks_real_button_parent_id_style_and_der():
    code = NATIVE.read_text()
    assert set(re.findall(r'extern\s+\w+\s+(\w+)\(', code)) == {
        'GetAncestor', 'GetDlgCtrlID', 'IsWindowEnabled', 'GetWindowLongW', 'SendMessageTimeoutW'}
    assert 'SendMessageTimeoutW(yes,0x00F5,UIntPtr.Zero,IntPtr.Zero,3,200' in code
    assert 'GetAncestor(button,1)==dialog' in code and 'GetDlgCtrlID(button)==id' in code
    assert 'consumed.Add(key)' in code and code.index('consumed.Add(key)') < code.index('SendMessageTimeoutW(yes')
    assert 'process.StartTime.ToUniversalTime().Ticks!=started' in code
    assert 'dialogs!=1' in code and 'controls.Length>=16' in code
    assert code.index('unexpected_control_class') < code.index('var read=Native.ReadText(control)')
    assert not any(word in code for word in ('SendInput', 'SendKeys', 'PostMessage', 'SetActiveWindow',
        'SetForegroundWindow', 'SwitchDesktop', 'UNPROTECTED_FLAG', 'CertOpenStore'))


def test_actual_native_rejects_wrong_operation_zero_pid_and_changed_der_without_windows_calls(tmp_path):
    script = f"$ErrorActionPreference='Stop';Add-Type -Path @('{ROOT / 'scripts/CostFlowPublicRootObserver.cs'}','{NATIVE}');$rows=@{{}};"
    script += "$rows.stage=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm([IntPtr]123,1,1,'S-1-5-21',2,3,'unknown warning',$false,[byte[]](1));"
    script += "$rows.unowned=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm([IntPtr]123,1,1,'S-1-5-21',2,3,'delete captured context begin',$false,[byte[]](1));"
    script += "$rows.pid=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm([IntPtr]123,0,1,'S-1-5-21',2,3,'add exact public root begin',$false,[byte[]](1));"
    script += "$rows.der=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm([IntPtr]123,1,1,'S-1-5-21',2,3,'add exact public root begin',$false,[byte[]](1));$rows|ConvertTo-Json -Depth 4 -Compress"
    actual = run_pwsh(script, tmp_path)
    assert actual['der']['Reason'] == 'public_der_changed'
    for case in ('stage', 'unowned', 'pid'):
        assert actual[case]['Reason'] == 'operation_binding_not_proved'
    assert all(not row['Attempted'] and not row['MessageCompleted'] for row in actual.values())

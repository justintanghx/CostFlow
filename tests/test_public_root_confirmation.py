"""Exercise exact consent decisions with fake UI APIs; never touch a real store/UI."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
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
        candidate['control_observation']['controls'][0]['text'] = 'Do you want to DELETE the following certificate from the Root Store?'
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
    question = 'Do you want to DELETE the following certificate from the Root Store?' if case == 'unowned_delete' else 'Do you want to install this certificate?'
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
        'EnumThreadWindows', 'GetAncestor', 'GetDlgCtrlID', 'IsWindowEnabled', 'GetWindowLongW', 'SendMessageTimeoutW'}
    assert 'SendMessageTimeoutW(yes,0x00F5,UIntPtr.Zero,IntPtr.Zero,3,200' in code
    assert 'GetAncestor(button,1)==dialog' in code and 'GetDlgCtrlID(button)==id' in code
    assert 'consumed.Add(key)' in code and code.index('consumed.Add(key)') < code.index('SendMessageTimeoutW(yes')
    assert 'process.StartTime.ToUniversalTime().Ticks==started' in code
    assert 'targets.Windows.Length!=1' in code and 'controls.Length>=16' in code
    assert code.count('FindTargetWindows(pid,tid,sid,session,started)') == 2
    assert 'Native.Windows(IntPtr.Zero)' not in code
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


# A local user32 ABI shim drives the actual DllImport path. Its catalog contains
# 120 global windows; EnumThreadWindows invokes callbacks only for the requested
# native TID. No real UI, user input, certificate store or private value is used.
THREAD_ENUM_SHIM = r'''
#include <stdint.h>
#include <errno.h>
#include <unistd.h>
static int mode, calls, clicks, visits;
typedef int (*visit_fn)(intptr_t, intptr_t);
void MockSetCase(int value) {mode=value;calls=clicks=visits=0;}
int MockEnumCalls(void) {return calls;}
int MockClickCalls(void) {return clicks;}
int MockVisits(void) {return visits;}
int EnumThreadWindows(uint32_t tid,visit_fn visit,intptr_t parameter) {
    calls++;
    if(tid!=456 || mode==15) {errno=5;return 0;}
    if(mode==21 || mode==27 || ((mode==22 || mode==23) && calls<=2) ||
        (mode==24 && calls==2) || (mode==25 && calls>=3) ||
        (mode==26 && clicks>0)) {errno=0;return 0;}
    if(mode==9 || (mode==20 && calls>=3)) usleep(250000);
    int target=mode==2 ? 33 : mode==10 && calls>=3 ? 119 : 120;
    for(int global=1;global<=120;global++) {
        uint32_t row_tid=global==target ? 456 : 900+(uint32_t)global;
        if(row_tid!=tid) continue;
        visits++;
        if(!visit(global,parameter)) return 0;
    }
    if(mode==3 || (mode==11 && calls>=3) || (mode==23 && calls>=3)) {
        visits++;
        if(!visit(121,parameter)) return 0;
    }
    if(mode==5 || (mode==16 && calls>=3)) {errno=5;return 0;}
    return 1;
}
intptr_t GetAncestor(intptr_t hwnd,uint32_t flag) {return mode==2 ? 33 : 120;}
int GetDlgCtrlID(intptr_t hwnd) {return hwnd==1003 ? 6 : hwnd==1004 ? 7 : 0;}
int IsWindowEnabled(intptr_t hwnd) {return 1;}
int GetWindowLongW(intptr_t hwnd,int index) {return 0;}
intptr_t SendMessageTimeoutW(intptr_t hwnd,uint32_t message,uintptr_t wp,intptr_t lp,
    uint32_t flags,uint32_t milliseconds,uintptr_t *result) {
    if(hwnd!=1003 || message!=0xF5 || wp || lp || flags!=3 || milliseconds!=200) return 0;
    clicks++;*result=0;return 1;
}
'''

THREAD_ENUM_METADATA = r'''
using System;
using System.Runtime.InteropServices;
namespace CostFlow.PublicRootConfirmation {
public static class MockUser32 {
    [DllImport("user32.dll")] public static extern void MockSetCase(int value);
    [DllImport("user32.dll")] public static extern int MockEnumCalls();
    [DllImport("user32.dll")] public static extern int MockClickCalls();
    [DllImport("user32.dll")] public static extern int MockVisits();
    public static void Load(string path) {
        var library=NativeLibrary.Load(path);
        NativeLibrary.SetDllImportResolver(typeof(Consent).Assembly,
            (name,assembly,search)=>name=="user32.dll" ? library : IntPtr.Zero);
    }
}}
namespace CostFlow.PublicRootObservation {
public static class Native {
    public static uint Pid;public static int Mode,Reads,MetadataReads,UnrelatedReads,SidReads;
    public static string[] Texts;public static int FailText=-1,CapText=-1;
    public sealed class TextRead {public string Value;public bool Success;public bool CharacterCapReached;public int Error;}
    static int Target {get {return Mode==2 ? 33 : Mode==10 &&
        CostFlow.PublicRootConfirmation.MockUser32.MockEnumCalls()>=3 ? 119 : 120;}}
    static bool Bound(IntPtr hwnd) {
        int h=hwnd.ToInt32();bool bound=h==Target || h==121 || (h>=1001 && h<=1004);
        if(!bound) UnrelatedReads++;return bound;
    }
    public static uint ProcessId(IntPtr hwnd) {
        MetadataReads++;if(Mode==6 || (Mode==18 &&
            CostFlow.PublicRootConfirmation.MockUser32.MockEnumCalls()>=3))throw new Exception("synthetic metadata failure");
        return Bound(hwnd) ? Mode==7 ? Pid+1 : Pid : Pid+99;
    }
    public static uint ThreadId(IntPtr hwnd) {return Bound(hwnd) ? Mode==8 || (Mode==17 &&
        CostFlow.PublicRootConfirmation.MockUser32.MockEnumCalls()>=3) ? 457u : 456u : 999u;}
    public static bool Visible(IntPtr hwnd) {return Bound(hwnd);}
    public static string ClassName(IntPtr hwnd) {
        int h=hwnd.ToInt32();
        if(h<1001) return Mode==4 || (Mode==19 &&
            CostFlow.PublicRootConfirmation.MockUser32.MockEnumCalls()>=3) ? "CredentialWidget" : "#32770";
        return h<1003 ? "Static" : "Button";
    }
    public static string ProcessSid(uint pid) {SidReads++;return Mode==12 && SidReads>1 ? "S-1-5-99" : "S-1-5-21";}
    public static string WindowStation() {return "WinSta0";}
    public static string ThreadDesktop(uint tid) {return "Default";}
    public static IntPtr Owner(IntPtr hwnd) {return IntPtr.Zero;}
    public static bool ReadOnlyEdit(IntPtr hwnd) {return false;}
    public static bool PasswordEdit(IntPtr hwnd) {return false;}
    public static IntPtr[] Windows(IntPtr hwnd) {
        if(hwnd==IntPtr.Zero)throw new Exception("global enumeration forbidden");
        return new[] {(IntPtr)1001,(IntPtr)1002,(IntPtr)1003,(IntPtr)1004};
    }
    public static TextRead ReadText(IntPtr hwnd) {
        Reads++;int index=hwnd.ToInt32()-1001;string value=Texts!=null ? Texts[index] : hwnd.ToInt32()==1001 ?
            "CostFlow Internal CA 87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4" :
            hwnd.ToInt32()==1002 ? "Do you want to install this certificate?" :
            hwnd.ToInt32()==1003 ? "&Yes" : "&No";
        bool success=index!=FailText;
        return new TextRead {Value=success ? value : "",Success=success,Error=success ? 0 : 1460,CharacterCapReached=index==CapText};
    }
}}
'''


@pytest.fixture(scope='module')
def native_thread_shim(tmp_path_factory):
    gcc = shutil.which('gcc')
    if not gcc or not sys.platform.startswith('linux'):
        pytest.skip('This offline user32 ABI shim requires Linux and gcc')
    directory = tmp_path_factory.mktemp('public-root-user32-shim')
    source, library = directory / 'user32.c', directory / 'libuser32.so'
    source.write_text(THREAD_ENUM_SHIM)
    subprocess.run([gcc, '-shared', '-fPIC', '-O2', '-Wall', '-Werror', '-o', str(library), str(source)],
                   capture_output=True, text=True, check=True)
    return library


@pytest.mark.parametrize('case', ['valid', 'other_ca', 'other_sha1', 'other_operation',
    'old_generic_question', 'read_failure', 'character_cap', 'missing_fingerprint',
    'unowned_delete', 'other_der'])
def test_actual_ps_and_native_confirm_observed_exact_owned_root_delete_only(
        tmp_path, native_thread_shim, case):
    evidence = ROOT / 'docs/signing-owner-approval/run-37165794918.observation.json'
    assert hashlib.sha256(evidence.read_bytes()).hexdigest() == '6e01228ac0b146e793077fefce3ef20a665f1f8e16a9fed034129cf77185a213'
    observed = json.loads(evidence.read_text())
    predicates = observed['confirmations'][1]['decision']['predicates']
    assert len(predicates) == 18 and sum(predicates.values()) == 17
    assert [name for name, passed in predicates.items() if not passed] == ['exact_operation_question']
    controls = observed['candidates'][1]['control_observation']['controls']
    texts = [row['text'] for row in controls if row['class'] == 'Static']
    texts += [row['text'] for row in controls if row['class'] == 'Button']
    question = 'Do you want to DELETE the following certificate from the Root Store?'
    assert question in texts[1] and texts[2:] == ['&Yes', '&No']
    if case == 'other_ca':
        texts[1] = texts[1].replace('CostFlow Internal CA', 'Other CA')
    elif case == 'other_sha1':
        texts[1] = texts[1].replace('87734B6E F04C407D 3DC2E149 06C8ECBE EAEB8EC4', 'FFFFFFFF ' * 5)
    elif case == 'old_generic_question':
        texts[1] = texts[1].replace(question, 'Do you want to delete this certificate?')
    elif case == 'missing_fingerprint':
        texts[1] = texts[1].split('Thumbprint (sha1)', 1)[0]
    data, metadata = tmp_path / 'texts.json', tmp_path / 'metadata.cs'
    data.write_text(json.dumps(texts))
    metadata.write_text(THREAD_ENUM_METADATA)
    script = f"$ErrorActionPreference='Stop';Add-Type -Path @('{metadata}','{NATIVE}');" + helpers()
    script += observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch',
        'Get-PublicRootObservationScope', 'Read-PublicRootDialogControls', 'New-PublicRootDialogObservation')
    script += f"[CostFlow.PublicRootConfirmation.MockUser32]::Load('{native_thread_shim}');[CostFlow.PublicRootConfirmation.MockUser32]::MockSetCase(1);[CostFlow.PublicRootObservation.Native]::Pid=$PID;[CostFlow.PublicRootObservation.Native]::Texts=@(Get-Content -Raw '{data}'|ConvertFrom-Json);"
    if case == 'read_failure':
        script += '[CostFlow.PublicRootObservation.Native]::FailText=1;'
    elif case == 'character_cap':
        script += '[CostFlow.PublicRootObservation.Native]::CapText=1;'
    stage = 'add exact public root begin' if case == 'other_operation' else 'delete captured context begin'
    owned = '$false' if case == 'unowned_delete' else '$true'
    script += f"$p=[Diagnostics.Process]::GetCurrentProcess();$der=[IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}');$id=Get-PublicRootIdentity $der;"
    if case == 'other_der':
        script += "$id.sha256=('F'*64);$der=[byte[]](1);"
    script += f"$control=@{{stage='{stage}';importer_pid=$PID;native_thread_id=456;importer_started_ticks=$p.StartTime.ToUniversalTime().Ticks;owned_cleanup={owned}}};$row=@{{pid=$PID;tid=456;class='#32770'}};$candidate=New-PublicRootDialogObservation ([IntPtr]120) $row $PID 456 'S-1-5-21' 'S-1-5-21' $p.SessionId $p.SessionId '{stage}' $id {owned};"
    script += "$importer=@{alive=$true;pid=$PID;started_ticks=$p.StartTime.ToUniversalTime().Ticks;sid='S-1-5-21';session=$p.SessionId;window_station='WinSta0';thread_desktop='Default'};$decision=Get-PublicRootConfirmationDecision $candidate $control $importer 'S-1-5-21' $p.SessionId $id;"
    script += f"$native=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm([IntPtr]120,$PID,456,'S-1-5-21',$p.SessionId,$p.StartTime.ToUniversalTime().Ticks,'{stage}',{owned},$der);@{{decision=$decision;native=$native;clicks=[CostFlow.PublicRootConfirmation.MockUser32]::MockClickCalls();unrelated_reads=[CostFlow.PublicRootObservation.Native]::UnrelatedReads}}|ConvertTo-Json -Depth 5 -Compress"
    actual = run_pwsh(script, tmp_path)
    assert len(actual['decision']['predicates']) == 18 and actual['unrelated_reads'] == 0
    assert actual['decision']['allowed'] is (case == 'valid')
    assert actual['native']['Attempted'] is (case == 'valid')
    assert actual['clicks'] == (1 if case == 'valid' else 0)
    if case == 'valid':
        assert all(actual['decision']['predicates'].values()) and actual['native']['MessageCompleted']
    elif case in ('read_failure', 'character_cap'):
        assert not actual['decision']['predicates']['safe_controls']
        assert actual['native']['Reason'] == 'fresh_text_incomplete'
    elif case == 'other_der':
        assert actual['native']['Reason'] == 'public_der_changed'
    elif case == 'unowned_delete':
        assert actual['native']['Reason'] == 'operation_binding_not_proved'
    else:
        assert actual['native']['Reason'] == 'exact_operation_text_not_proved'


@pytest.mark.parametrize('mode,reason', [
    (1, ''), (2, ''), (3, 'multiple_target_windows'),
    (4, 'unexpected_target_window'), (5, 'target_window_enumeration_failed'),
    (6, 'target_window_enumeration_exception'), (7, 'target_window_identity_changed'),
    (8, 'target_window_identity_changed'), (9, 'target_window_enumeration_timeout'),
    (10, 'final_button_binding_changed'), (11, 'multiple_target_windows'),
    (12, 'fresh_importer_binding_not_proved'), (13, 'fresh_importer_binding_not_proved'),
    (14, 'fresh_importer_binding_not_proved'), (15, 'target_window_enumeration_failed'),
    (16, 'target_window_enumeration_failed'), (17, 'target_window_identity_changed'),
    (18, 'target_window_enumeration_exception'), (19, 'unexpected_target_window'),
    (20, 'target_window_enumeration_timeout'), (21, 'target_window_pending'),
])
def test_actual_discovery_and_native_confirmation_scope_complete_thread_enumeration(
        tmp_path, native_thread_shim, mode, reason):
    metadata = tmp_path / 'metadata.cs'
    metadata.write_text(THREAD_ENUM_METADATA)
    script = f"$ErrorActionPreference='Stop';Add-Type -Path @('{metadata}','{NATIVE}');" + helpers()
    script += f"[CostFlow.PublicRootConfirmation.MockUser32]::Load('{native_thread_shim}');"
    script += f"[CostFlow.PublicRootConfirmation.MockUser32]::MockSetCase({mode});[CostFlow.PublicRootObservation.Native]::Mode={mode};[CostFlow.PublicRootObservation.Native]::Pid=$PID;"
    script += "$p=[Diagnostics.Process]::GetCurrentProcess();$session=$p.SessionId;$started=$p.StartTime.ToUniversalTime().Ticks;"
    if mode == 13:
        script += '$started++;'
    elif mode == 14:
        script += '$session++;'
    script += "$control=@{importer_pid=$PID;native_thread_id=456;importer_started_ticks=$started};$found=Get-PublicRootTargetWindows $control 'S-1-5-21' $session;$result=$null;"
    script += f"if($found.Complete -and $found.Windows.Length -eq 1){{$der=[IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}');$result=[CostFlow.PublicRootConfirmation.Consent]::TryConfirm($found.Windows[0],$PID,456,'S-1-5-21',$session,$started,'add exact public root begin',$false,$der)}};"
    script += "@{found=$found;result=$result;enumerations=[CostFlow.PublicRootConfirmation.MockUser32]::MockEnumCalls();visits=[CostFlow.PublicRootConfirmation.MockUser32]::MockVisits();clicks=[CostFlow.PublicRootConfirmation.MockUser32]::MockClickCalls();text_reads=[CostFlow.PublicRootObservation.Native]::Reads;unrelated_metadata_reads=[CostFlow.PublicRootObservation.Native]::UnrelatedReads;windows=@($found.Windows|ForEach-Object {$_.ToInt64()})}|ConvertTo-Json -Depth 5 -Compress"
    actual = run_pwsh(script, tmp_path)
    assert actual['unrelated_metadata_reads'] == 0
    assert actual['found']['Pending'] is (mode == 21)
    if not reason:
        assert actual['found']['Complete'] and actual['found']['Scanned'] == 1
        assert actual['windows'] == [33 if mode == 2 else 120]
        assert actual['enumerations'] == actual['visits'] == 3
        assert actual['result']['Attempted'] and actual['result']['MessageCompleted']
        assert actual['clicks'] == 1
    else:
        final_rejection = mode in (10, 11, 16, 17, 18, 19, 20)
        rejected = actual['result'] if final_rejection else actual['found']
        assert rejected['Reason'] == reason
        assert actual['clicks'] == 0
        if final_rejection:
            assert actual['found']['Complete'] and actual['enumerations'] == 3
            assert not actual['result']['Attempted']
        else:
            assert not actual['found']['Complete'] and actual['result'] is None
            assert actual['text_reads'] == 0
        if mode in (5, 15):
            assert actual['found']['Error'] == 5


def test_observer_discovery_uses_same_target_thread_enumerator_before_any_dialog_text():
    code = (ROOT / 'scripts/Observe-PublicRootDialog.ps1').read_text()
    assert 'Native]::Windows([IntPtr]::Zero)' not in code
    assert '$found=Get-PublicRootTargetWindows $control $sid $session' in code
    assert code.index('if(-not $found.Complete -and -not $found.Pending)') < code.index('foreach($window in $targetWindows)')
    assert '$targetWindows=@($found.Windows)' in code


@pytest.mark.parametrize('execution_mode', ['Rehearse', 'Sign'])
@pytest.mark.parametrize('mode', [22, 21, 27, 26, 23, 15, 7, 3, 24, 25])
def test_actual_observation_loop_waits_only_before_reservation_within_same_deadline(
        tmp_path, native_thread_shim, mode, execution_mode):
    metadata = tmp_path / 'metadata.cs'
    metadata.write_text(THREAD_ENUM_METADATA)
    control_path = tmp_path / 'control.json'
    observer = ROOT / 'scripts/Observe-PublicRootDialog.ps1'
    script = f"$ErrorActionPreference='Stop';Set-StrictMode -Version Latest;Add-Type -Path @('{metadata}','{NATIVE}');" + helpers()
    script += observer_function('Get-PublicRootIdentity', 'Get-PublicRootDialogMatch',
        'Get-PublicRootObservationScope', 'Read-PublicRootDialogControls',
        'New-PublicRootDialogObservation', 'Merge-PublicRootObservation', 'Write-Observation')
    script += f"[CostFlow.PublicRootConfirmation.MockUser32]::Load('{native_thread_shim}');[CostFlow.PublicRootConfirmation.MockUser32]::MockSetCase({mode});[CostFlow.PublicRootObservation.Native]::Mode={mode};[CostFlow.PublicRootObservation.Native]::Pid=$PID;"
    script += f"$Directory='{tmp_path}';$raw=[IO.File]::ReadAllBytes('{ROOT / 'scripts/public/costflow_ca.cer'}');$publicIdentity=Get-PublicRootIdentity $raw;$p=[Diagnostics.Process]::GetCurrentProcess();$sid='S-1-5-21';$session=$p.SessionId;"
    stage = 'delete captured context begin' if mode == 27 else 'add exact public root begin'
    script += f"$testControl=@{{importer_pid=$PID;native_thread_id=456;importer_started_ticks=$p.StartTime.ToUniversalTime().Ticks;stage='{stage}';owned_cleanup=$true;reported_context=$null;stop=$false}};$controlPath='{control_path}';"
    script += "$testControl|ConvertTo-Json -Compress|Set-Content -LiteralPath $controlPath;$state=@{latest=$null;candidates=@();images=@();confirmations=@();consent_sent=$false;confirmation_blocked=$false;completed=$false;cleanup_qualified=$false;empty_observation_proves_no_dialog=$false};"
    # Run the production while/deadline/catch/finally AST. Only elapsed time and
    # sleep are simulated; enumeration, observation, reservation and consent are
    # the actual helpers. This avoids adding timing/test switches to production.
    script += f"$Mode='{execution_mode}';"
    script += "$clock=[pscustomobject]@{Elapsed=[pscustomobject]@{TotalSeconds=0}};$seen=@{};$sample=0;$confirmationLedger=@{};$sleeps=0;$loopHistory=@();"
    script += "function Save-PublicDialogImage {return @{captured=$false;reason='offline_no_png'}};"
    script += f"$case={mode};function Start-Sleep([int]$Milliseconds){{if($Milliseconds -ne 1000){{throw 'UNCHANGED_POLL_REQUIRED'}};$script:sleeps++;$e=$state.latest.target_enumeration;$script:loopHistory+=,@{{stage=$state.latest.stage;enumeration=$e;text_reads=[CostFlow.PublicRootObservation.Native]::Reads;clicks=[CostFlow.PublicRootConfirmation.MockUser32]::MockClickCalls();confirmations=$state.confirmations.Count}};$clock.Elapsed.TotalSeconds+=50;"
    script += "if($case -eq 22 -and [CostFlow.PublicRootConfirmation.MockUser32]::MockClickCalls() -gt 0){$testControl.stop=$true};"
    script += "if($case -eq 27){if($script:sleeps -eq 2){$testControl.stage='delete captured context returned'};if($script:sleeps -eq 3){$testControl.stop=$true}};"
    script += "if($case -eq 26){if($script:sleeps -eq 2){$testControl.stage='add exact public root returned'};if($script:sleeps -eq 3){$testControl.stop=$true}};"
    script += "$testControl|ConvertTo-Json -Compress|Set-Content -LiteralPath $controlPath};"
    script += f"$a=[Management.Automation.Language.Parser]::ParseFile('{observer}',[ref]$null,[ref]$null);$outer=@($a.EndBlock.Statements|Where-Object {{$_ -is [Management.Automation.Language.TryStatementAst]}})[0];$loop=@($outer.Body.Statements|Where-Object {{$_ -is [Management.Automation.Language.WhileStatementAst]}})[0];$deadline=$outer.Body.Statements[-1];"
    script += "$entry='try{'+$loop.Extent.Text+[Environment]::NewLine+$deadline.Extent.Text+'}catch'+$outer.CatchClauses[0].Body.Extent.Text+'finally'+$outer.Finally.Extent.Text;. ([scriptblock]::Create($entry));"
    script += "@{state=$state;ledger=$confirmationLedger;history=$loopHistory;elapsed=$clock.Elapsed.TotalSeconds;enumerations=[CostFlow.PublicRootConfirmation.MockUser32]::MockEnumCalls();clicks=[CostFlow.PublicRootConfirmation.MockUser32]::MockClickCalls();text_reads=[CostFlow.PublicRootObservation.Native]::Reads;unrelated_reads=[CostFlow.PublicRootObservation.Native]::UnrelatedReads;persisted=(Get-Content -Raw (Join-Path $Directory 'observation.json')|ConvertFrom-Json)}|ConvertTo-Json -Depth 12 -Compress"
    actual = run_pwsh(script, tmp_path)
    assert actual['unrelated_reads'] == 0
    assert actual['persisted']['cleanup_qualified'] is False
    assert actual['persisted']['empty_observation_proves_no_dialog'] is False
    history, state = actual['history'], actual['state']
    if mode in (22, 26, 27):
        assert state['completed'] and 'observer_failed' not in state
        assert actual['elapsed'] < 220
        if mode == 22:
            assert all(row['enumeration']['pending'] and not row['enumeration']['complete']
                       and row['text_reads'] == row['clicks'] == 0 for row in history[:2])
            assert history[2]['enumeration']['complete'] and actual['enumerations'] == 5
        elif mode == 26:
            assert history[0]['enumeration']['complete'] and history[0]['clicks'] == 1
            assert history[1]['enumeration']['pending'] and not history[1]['enumeration']['complete']
            assert history[1]['text_reads'] == history[0]['text_reads']
            assert history[2]['stage'] == 'add exact public root returned' and actual['enumerations'] == 4
        else:
            assert all(row['enumeration']['pending'] and row['text_reads'] == 0 for row in history[:2])
            assert history[2]['stage'] == 'delete captured context returned'
            assert actual['enumerations'] == 2 and actual['clicks'] == actual['text_reads'] == 0
        assert actual['clicks'] == (0 if mode == 27 else 1)
        assert len(state['confirmations']) == (0 if mode == 27 else 1)
    else:
        assert state['observer_failed'] and not state['completed']
        if mode == 21:
            assert state['observation_deadline_reached'] and actual['elapsed'] >= (1240 if execution_mode == 'Sign' else 220)
            assert len(history) == actual['enumerations'] == (25 if execution_mode == 'Sign' else 5)
            assert all(row['enumeration']['pending'] and not row['enumeration']['complete'] for row in history)
        elif mode in (24, 25):
            assert actual['enumerations'] == (2 if mode == 24 else 3)
            assert actual['ledger'] == {'add': True} and len(state['confirmations']) == 1
            assert state['confirmations'][0]['attempt_reserved']
            assert not state['confirmations'][0]['message_attempted']
            assert state['confirmation_blocked'] and not history
        else:
            assert 'target_enumeration_failure' in state
        assert actual['clicks'] == 0
        if mode not in (24, 25):
            assert actual['text_reads'] == 0 and actual['ledger'] == {}


@pytest.mark.parametrize('case', ['valid', 'no_confirmation', 'unapproved', 'two_deletes',
    'other_root', 'public_mode', 'publisher_revocation_claim', 'system_policy_change'])
def test_internal_signing_approval_has_only_same_explicit_public_root_consent(tmp_path, case):
    from tests.test_cloud_signing_trust import internal_scope

    value = json.loads((ROOT / 'scripts/cloud_signing_approval.json').read_text())
    value['enabled'] = True
    value['confirmation']['approved'] = True
    value['signing'].update(approved=True, zero_spend_sha256='a' * 64, trust=internal_scope())
    if case == 'no_confirmation':
        del value['confirmation']
    elif case == 'unapproved':
        value['confirmation']['approved'] = False
    elif case == 'two_deletes':
        value['confirmation']['max_owned_delete_attempts'] = 2
    elif case == 'other_root':
        value['signing']['trust']['root_sha256'] = 'b' * 64
    elif case == 'public_mode':
        value['signing']['trust']['mode'] = 'disposable-current-user-root-v1'
    elif case == 'publisher_revocation_claim':
        value['signing']['trust']['publisher_revocation_qualified'] = True
    elif case == 'system_policy_change':
        value['signing']['trust']['system_revocation_settings_changed'] = True
    path = tmp_path / 'signing-approval.json'
    path.write_text(json.dumps(value))
    script = "Set-StrictMode -Version Latest;" + helpers()
    script += f"$ok=$false;try{{[void](Read-PublicRootConfirmationApproval '{path}' '{hashlib.sha256(path.read_bytes()).hexdigest()}');$ok=$true}}catch{{}};@{{accepted=$ok}}|ConvertTo-Json -Compress"
    assert run_pwsh(script, tmp_path)['accepted'] is (case == 'valid')

"""Actual offline CLI/JSON transport with synthetic Win32/COM facts, never native qualification."""

import copy
import hashlib
import json
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as native
from scripts import cloud_windows_owned_product as owned

SOURCE = {"commit": "a" * 40, "tree": "b" * 40}


@pytest.fixture
def product_transport(tmp_path, monkeypatch):
    image = tmp_path / "CostFlow.exe"
    image.write_bytes(b"synthetic product image, no executable or signature")
    target = {"pid": 10, "hwnd": 20, "created": 3, "path": str(image), "bytes": image.stat().st_size,
              "sha256": qa.digest(image), "native_creation_filetime": 30}
    def command(source, **_options):
        # Actual execute_window_observer and bind_product_gui_target in the child;
        # only Windows/COM/source-runtime adapters are synthetic on Linux.
        program = '''
import ctypes,json,os,sys,time
from pathlib import Path
sys.path.insert(0,ROOT)
from scripts import cloud_windows_historical_diagnostic as n
request=json.loads(os.environ['COSTFLOW_OBSERVER_GUI_TARGET']);t=request['target']
change=os.environ.get('COSTFLOW_TEST_PRODUCT_CHANGE','')
if change=='timeout':time.sleep(2)
source=SOURCE
n.cloud_dev.check_python=lambda:None
n.cloud_dev.check_locks=lambda:None
n.selfcheck_source=lambda _source:None
n.default_desktop=lambda checks:None
context={'session_query_succeeded':True,'session_id':1,'station_available':True,
 'station_is_winsta0':True,'thread_desktop_available':True,'thread_desktop_is_default':True}
n.desktop_context=lambda:context
n.local_process_session=lambda pid:1
n.local_session_active=lambda session:True
class P:
 def create_time(self):return t['created']
 def exe(self):return t['path']
sys.modules['psutil']=type('PS',(),{'Process':staticmethod(lambda pid:P())})
identity={'pid':t['pid'],'creation':t['native_creation_filetime']+(change=='reuse'),'path':Path(t['path'])}
n.hold_owned_handle=lambda pid,path:{'identity':identity,'api':None,'handle':None}
n.read_owned_handle=lambda *a,**kw:identity
def close(binding):
 if change=='cleanup':raise n.ObserverPrimitiveFailure('owned.handle.close')
n.close_owned_handle=close
def hwndpid(hwnd,pointer):
 ctypes.cast(pointer,ctypes.POINTER(ctypes.c_uint32))[0]=t['pid']+(change=='owner')
 return 11
def classname(hwnd,out,size):
 out.value='TkTopLevel' if request['product_role']=='splash' else 'QtSynthetic'
 return len(out.value)
def title(hwnd,out,size):out.value='CostFlow_X';return len(out.value)
api=type('API',(),{})()
api.IsWindow=lambda hwnd:True
api.IsWindowVisible=lambda hwnd:True
api.IsWindowEnabled=lambda hwnd:True
api.IsChild=lambda root,hwnd:root==t['hwnd'] and hwnd==50
api.GetAncestor=lambda hwnd,flag:t['hwnd'] if hwnd==50 else hwnd
api.GetParent=lambda hwnd:40 if hwnd==50 else 0
api.GetWindowThreadProcessId=hwndpid
api.GetClassNameW=classname
api.GetWindowTextW=title
api.GetDlgItem=lambda hwnd,item:50
def locale(out,size):out.value='zh-CN' if change=='locale' else 'en-US';return len(out.value)+1
api.GetUserDefaultLocaleName=locale
ctypes.WinDLL=lambda *a,**kw:api
if os.environ.get('COSTFLOW_TEST_PRODUCT_LEGACY')=='1':n.signatures._bound_file=lambda *a:None
uia={'control_type_id':50032,'window_pattern':True,'is_modal':change=='modal',
 'is_dialog':change=='modal','pid':t['pid']+(change=='uia-pid'),'native_hwnd':t['hwnd'],
 'offscreen':False,'enabled':True,'property_errors':{}}
if change=='unknown-modal':uia['is_modal']=None
if change=='property-error':uia['property_errors']={'PRIVATE':{'predicate':'private','message':'SID API body'}}
if request['product_role']=='updater-progress':
 uia.update(is_modal=True,is_dialog=True,private_name={'state':'measured','text':'CostFlow Update'})
 rows=[]
 for kind,text,handle in [(50020,'Installing Update',0),(50020,'Updating to version 2.4.7-rc.1, please wait...',0),(50012,'',40),(50000,'OK',50)]:
  rows.append({'depth':1,'properties':{'pid':t['pid'],'native_hwnd':handle,'control_type_id':kind,'enabled':True,'is_modal':False,'is_dialog':False,'window_pattern':False,'keyboard_focus':kind==50000},
   'name':{'state':'measured','text':text},'property_errors':{}})
 if change=='unknown-button':rows[-1]['name']['text']='Install'
 if change=='extra-button':rows.append(dict(rows[-1]))
 if change=='unknown-text':rows[0]['name']['text']='Allow security exception'
 if change=='no-progress':rows.pop(2)
 if change=='body-incomplete':rows[0]['property_errors']={'pid':'private API'}
 if change.startswith('root-offscreen'):
  uia['offscreen']=None
  uia['property_errors']={'offscreen':{'kind':'NativeFailure','hresult':'0x00000000','predicate':'passive.uia.offscreen.unsupported'}}
  if change=='root-offscreen-read':uia['property_errors']['offscreen']['hresult']='0x80004005'
  if change=='root-offscreen-cleanup':uia['property_errors']['offscreen']['cleanup']=['passive.uia.offscreen.clear']
  if change=='root-offscreen-unknown':uia['property_errors']['offscreen']['predicate']='PRIVATE'
 if change in {'unsupported','read-error','unsupported-cleanup','unknown-predicate','unsupported-window','titlebar','titlebar-child','titlebar-focus','titlebar-duplicate'}:
  for row in rows:
   for key in ('window_pattern','is_modal','is_dialog'):
    row['properties'][key]=None
    row['property_errors'][key]={'kind':'NativeFailure','hresult':'0x00000000','predicate':'passive.uia.'+key+'.unsupported'}
  if change=='read-error':rows[0]['property_errors']['is_modal']['hresult']='0x80004005'
  if change=='unsupported-cleanup':rows[0]['property_errors']['is_modal']['cleanup']=['passive.uia.is_modal.clear']
  if change=='unknown-predicate':rows[0]['property_errors']['is_modal']['predicate']='PRIVATE SID'
  if change=='unsupported-window':rows[0]['properties']['control_type_id']=50032
  if change.startswith('titlebar'):
   rows.append({'depth':1,'properties':dict(rows[0]['properties'],control_type_id=50037,keyboard_focus=change=='titlebar-focus'),
     'name':{'state':'measured','text':''},'property_errors':dict(rows[0]['property_errors'])})
   if change=='titlebar-child':rows.append({'depth':2,'properties':dict(rows[-1]['properties'],control_type_id=50000),
     'name':{'state':'measured','text':'Close'},'property_errors':{}})
   if change=='titlebar-duplicate':rows.append(dict(rows[-1]))
 def native_window(*a,**kw):
  # COM navigation/read facts are synthetic, but the production descendant
  # traversal and rejection predicates run before the real role classifier.
  collected=[]
  def inspect(node,value,depth):collected.append(rows[node-1])
  def read(node):return {**rows[node-1]['properties'],'property_errors':rows[node-1]['property_errors']}
  scan=n.passive.bounded_descendant_scan(0,t['pid'],lambda root:1 if root==0 else None,
    lambda node:node+1 if node<len(rows) else None,read,lambda node:None,lambda:True,
    operation_scope=kw.get('operation_scope'),inspect_node=inspect)
  uia['descendant_scan']=scan
  uia['body']={'complete':True,'text_complete':True,'input_policy':scan.get('input_policy'),'warning_text':False,'rows':collected}
  return {'root_owner_hwnd':t['hwnd'],'parent_hwnd':0,'uia':uia}
else:
 def native_window(*a,**kw):return {'root_owner_hwnd':t['hwnd'],'parent_hwnd':0,'uia':uia}
n.passive.native_window=native_window
try:
 value=n.execute_window_observer(source,direct_baseline=True)
 if change=='extra':value['PRIVATE']='path SID API body'
 elif change=='missing':value.pop('target_root_facts')
 elif change=='type':value['target_root_facts']['root_pid_matches']=1
 elif change=='source':value['source']['commit']='c'*40
 elif change=='role':value['product_role']='splash' if request['product_role']=='login' else 'login'
 elif change=='target':value['target']['pid']+=1
 elif change=='native-pid':value['native_binding'][1]+=1
 print(json.dumps(value))
except Exception:
 print(json.dumps({'error':{'code':'private untrusted message path SID'}}));raise SystemExit(1)
'''.replace("ROOT", repr(str(native.ROOT))).replace("SOURCE", repr(source))
        return (sys._base_executable, "-I", "-S", "-B", "-c", program, "site", "script",
                "--observe-direct-baseline", "--source-commit", source["commit"], "--source-tree", source["tree"])
    monkeypatch.setattr(native, "observation_command", command)
    # The actual observation_process starts/reaps an actual subprocess. Its
    # Windows ready/handle attestation is the sole launcher adapter here.
    def verify(child, _args, metadata, _deadline, *_barrier):
        try:
            metadata.update(exit_code=child.wait(timeout=min(5, metadata['timeout_seconds'])), worker_ready=True)
        except subprocess.TimeoutExpired:
            metadata['timed_out'] = True
            raise
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=1)
            metadata['worker_reaped'] = True
    monkeypatch.setattr(native, "_verify_observation_process", verify)
    original = native.environment
    change = [""]
    monkeypatch.setattr(native, "environment", lambda: {**original(), "COSTFLOW_TEST_PRODUCT_CHANGE": change[0]})
    def run(role="login", mutation="", timeout=15):
        change[0] = mutation
        return native.run_json(*command(SOURCE), role="observation", timeout=timeout, gui_target=target, product_role=role)
    return SimpleNamespace(run=run, target=target, change=change)


@pytest.mark.parametrize("role,mutation", [("login", ""), ("login", "modal"), ("splash", "")])
def test_actual_product_worker_json_and_consumer_bind_exact_role(product_transport, role, mutation):
    value = product_transport.run(role, mutation)
    assert native.valid_product_gui_binding(value, SOURCE, product_transport.target, role, runtime=True)
    assert value["schema"] == "costflow.bound_product_target.v1"
    assert not native.valid_root_receipt(value, {"source": SOURCE, "target": {"pid": 10, "hwnd": 20, "creation": 30}})
    assert value["observer_runtime"]["worker_reaped"]


@pytest.mark.parametrize("role,mutation", [("login", item) for item in
    ("reuse", "owner", "uia-pid", "unknown-modal", "property-error", "cleanup", "extra", "missing", "type", "source", "role", "target", "native-pid")]
    + [("splash", "modal")])
def test_actual_product_worker_rejections_never_borrow_dpapi_or_fixture_shape(product_transport, role, mutation):
    with pytest.raises(native.HistoricalChildFailure) as caught:
        product_transport.run(role, mutation)
    assert caught.value.receipt["diagnostic_code"] in {"child.exit", "child.json_invalid"}
    assert not any(secret in json.dumps(caught.value.receipt) for secret in ("PRIVATE", "SID", str(product_transport.target["path"])))


@pytest.mark.parametrize("role", ["probe", "unknown", [], True])
def test_unrecognized_product_role_fails_before_child_start(product_transport, role):
    with pytest.raises(ValueError, match="product role"):
        product_transport.run(role)


def test_actual_child_timeout_is_reaped_and_never_accepts_partial_json(product_transport):
    with pytest.raises(native.HistoricalChildFailure) as caught:
        product_transport.run(mutation='timeout', timeout=1)
    receipt = caught.value.receipt
    assert receipt['diagnostic_code'] == 'child.timeout'
    assert receipt['child_process']['timed_out'] and receipt['child_process']['worker_reaped']


@pytest.mark.parametrize('change',['','locale','unknown-button','extra-button','unknown-text','no-progress','body-incomplete','owner',
 'unsupported','read-error','unsupported-cleanup','unknown-predicate','unsupported-window','titlebar','titlebar-child','titlebar-focus','titlebar-duplicate',
 'root-offscreen','root-offscreen-read','root-offscreen-cleanup','root-offscreen-unknown'])
def test_actual_product_child_progress_role_is_readonly_and_source_exact(product_transport,monkeypatch,change,tmp_path):
    image=tmp_path/'Update.exe'
    image.write_bytes(b'synthetic signed baseline updater, not executable')
    target=product_transport.target
    target.update(path=str(image),bytes=3874440,sha256='3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde')
    original=native.environment
    monkeypatch.setattr(native,'environment',lambda:{**original(),'COSTFLOW_TEST_PRODUCT_LEGACY':'1'})
    if change not in {'','unsupported','titlebar','root-offscreen'}:
        with pytest.raises(native.HistoricalChildFailure):
            product_transport.run('updater-progress',change)
    else:
        value=product_transport.run('updater-progress',change)
        assert native.valid_product_gui_binding(value,SOURCE,target,'updater-progress',runtime=True)
        assert not value['target_root_facts']['root_nonmodal']
        assert not any(k in json.dumps(value) for k in ('Installing Update','Updating to version','"body"'))


@pytest.mark.parametrize('case',['login','splash','hresult','cleanup','predicate','trusted-marker','property-state','extra-error'])
def test_only_progress_receipt_accepts_exact_canonical_root_offscreen(product_transport,monkeypatch,tmp_path,case):
    image=tmp_path/'Update.exe'
    image.write_bytes(b'synthetic updater receipt evidence only')
    target=product_transport.target
    target.update(path=str(image),bytes=3874440,sha256='3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde')
    original=native.environment
    monkeypatch.setattr(native,'environment',lambda:{**original(),'COSTFLOW_TEST_PRODUCT_LEGACY':'1'})
    value=product_transport.run('updater-progress','root-offscreen')
    assert native.valid_product_gui_binding(value,SOURCE,target,'updater-progress',runtime=True)
    bad=copy.deepcopy(value)
    role='updater-progress'
    error=bad['target_nonmodal_diagnostics']['property_errors']['offscreen']
    if case in {'login','splash'}:
        role=bad['product_role']=case
    elif case=='hresult':
        error['hresult']='0x80004005'
    elif case=='cleanup':
        error['cleanup_reported']=True
    elif case=='predicate':
        error['predicate']='passive.uia.offscreen.read'
    elif case=='trusted-marker':
        error['canonical_unsupported']=False
    elif case=='property-state':
        bad['target_nonmodal_diagnostics']['properties']['offscreen']='failed'
    else:
        bad['target_nonmodal_diagnostics']['property_errors']['is_modal']=dict(error)
    assert not native.valid_product_gui_binding(bad,SOURCE,target,role,runtime=True)


@pytest.fixture
def cli_driver(tmp_path, monkeypatch, product_transport):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"case": "", "invokes": 0, "counter": 0, "calls": []}))
    tool = tmp_path / "winapp.exe"
    program = '''
import json,sys,time
from pathlib import Path
p=Path(STATE);s=json.loads(p.read_text());a=sys.argv[1:]
if a==['--version']:print('0.7.0');raise SystemExit(0)
assert a[0]=='ui' and a[-3:]==['-w','20','--json'],a
verb=a[1];s['calls'].append(a);case=s['case']
user={'selector':'user-runtime','name':'用户名','type':'Edit','isPassword':False,
 'isEnabled':True,'isOffscreen':False,'width':80,'height':24}
button={'selector':'update-runtime','name':'立即更新','type':'Button','isInvokable':case!='pattern',
 'isEnabled':True,'isOffscreen':False,'width':80,'height':24}
if case=='timeout':time.sleep(2)
if verb=='inspect':v={'windows':[{'hwnd':20,'elements':[user]}]}
elif verb=='search':
 rows=[button,button] if case=='ambiguous' else [button]
 v={'matchCount':len(rows),'hasMore':False,'matches':rows}
elif verb=='get-property':v={'elementId':a[2],'element':user if a[2]=='user-runtime' else button}
elif verb=='get-value':v={'elementId':a[2],'text':USERNAME}
elif verb=='invoke':
 assert a[3:5]==['--action','invoke']
 s['invokes']+=1;s['counter']+=case!='no-effect'
 v={'elementId':a[2],'hwnd':21 if case=='wrong-window' else 20,
 'requestedAction':'invoke','performedAction':'invoke','pattern':'InvokePattern'}
else:raise AssertionError(verb)
p.write_text(json.dumps(s));print(json.dumps(v))
'''.replace("STATE", repr(str(state))).replace("USERNAME", repr(qa.USERNAME))
    tool.write_text("#!" + sys._base_executable + "\n" + program)
    tool.chmod(0o700)
    monkeypatch.setattr(owned.shutil, "which", lambda *_a, **_kw: str(tool))
    driver = owned.OwnedProductUIA(SOURCE, native.environment(), lambda: 60)
    native_identity = (11, 10, hashlib.sha256(b"QtSynthetic").hexdigest())
    monkeypatch.setattr(native, "gui_target_native_identity", lambda *_: native_identity)
    monkeypatch.setattr(native, "hold_owned_handle", lambda *_: {"identity": {"pid": 10, "creation": 30}, "api": None, "handle": None})
    monkeypatch.setattr(native, "close_owned_handle", lambda *_: None)
    monkeypatch.setattr(native, "read_owned_handle", lambda *_a, **_kw: {"pid": 10, "creation": 30, "exited": False})
    return driver, state, product_transport.target


@pytest.mark.parametrize("case", ["", "ambiguous", "pattern", "wrong-window", "timeout", "no-effect"])
def test_real_driver_cli_unique_control_explicit_invoke_and_effect(cli_driver, monkeypatch, case):
    driver, state, target = cli_driver
    value = json.loads(state.read_text())
    value["case"] = case
    state.write_text(json.dumps(value))
    # Actual driver.bind -> child producer -> JSON consumer, plus actual version
    # and UIA command transport. Win32/COM/attestation are synthetic adapters.
    def run():
        return qa.invoke_functional_update(SimpleNamespace(pid=10, create_time=lambda: 3), Path(target['path']),
            {key: target[key] for key in ('bytes','sha256')}, None, "立即更新", lambda: None,
            owned_driver=driver, target_hwnd=20, timeout=.05 if case == "timeout" else 20)
    if case in {"ambiguous", "pattern", "wrong-window", "timeout"}:
        with pytest.raises((RuntimeError, subprocess.TimeoutExpired)):
            run()
    else:
        result = run()
        assert result["invoked"] and not result["global_input_used"] and not result["formal_acceptance_qualified"]
    observed = json.loads(state.read_text())
    assert observed["invokes"] == (1 if case in {"", "no-effect", "wrong-window"} else 0)
    if case == "no-effect":
        assert observed["counter"] == 0  # Transport success alone cannot complete the product matrix.
    elif case == "":
        assert observed["counter"] == 1


@pytest.mark.parametrize("pid,hwnd,verb,args", [(11, 20, "inspect", ()), (10, None, "inspect", ()), (10, 20, "click", ("x",)),
    (10, 20, "invoke", ("x",)), (10, 20, "invoke", ("x", "--action", "click"))])
def test_driver_requires_exact_window_and_never_global_input(cli_driver, pid, hwnd, verb, args):
    driver, state, _target = cli_driver
    with pytest.raises(RuntimeError):
        driver.uia(verb, pid, *args, window=hwnd)
    assert not json.loads(state.read_text())["calls"]


def snapshot():
    return {"security": {name: [] for name in native.SECURITY_PROCESSES},
            "windows": {20: {"hwnd": 20, "pid": 10}}, "relations": {20: (20, 0, 0, True)}, "related_pids": {20: {10}}}


@pytest.mark.parametrize("mutation", [None, "background", "owner", "popup", "foreign-link", "hidden-owner", "disabled", "security", "missing"])
def test_scope_scalar_policy_rejects_real_predicates_without_background_body_contract(mutation):
    current = snapshot()
    owners = {20: {"pid": 10}}
    if mutation == "background":
        for hwnd in range(30, 38):
            current["windows"][hwnd] = {"hwnd": hwnd, "pid": hwnd + 100}
            current["relations"][hwnd] = (hwnd, 0, 0, True)
            current["related_pids"][hwnd] = {hwnd + 100}
    elif mutation == "owner":
        current["windows"][20]["pid"] = 11
    elif mutation in {"popup", "foreign-link"}:
        current["windows"][21] = {"hwnd": 21, "pid": 10 if mutation == "popup" else 11}
        current["relations"][21] = (20, 20, 0, True)
        current["related_pids"][21] = {10}
    elif mutation == "hidden-owner":
        current["windows"][21] = {"hwnd": 21, "pid": 11}
        current["relations"][21] = (21, 999, 0, True)
        current["related_pids"][21] = {11, 10}
    elif mutation == "disabled":
        current["relations"][20] = (20, 0, 0, False)
    elif mutation == "security":
        current["security"][next(iter(native.SECURITY_PROCESSES))] = [11]
    elif mutation == "missing":
        current["windows"].clear()
    if mutation in {None, "background"}:
        owned.target_policy(current, owners, {10: {}})
    else:
        with pytest.raises(RuntimeError):
            owned.target_policy(current, owners, {10: {}})


@pytest.mark.parametrize('mutation', ['', 'hidden-owner', 'link-read-failed', 'desktop-change'])
def test_snapshot_reads_native_links_and_rejects_unresolved_owners_without_background_uia(cli_driver, monkeypatch, mutation):
    import ctypes
    from ctypes import wintypes

    driver, _state, _target = cli_driver
    context = {'session_query_succeeded': True, 'session_id': 1, 'station_available': True,
               'station_is_winsta0': True, 'thread_desktop_available': True, 'thread_desktop_is_default': True}
    seen = [False]
    def desktop():
        value = dict(context)
        if mutation == 'desktop-change' and seen[0]:
            value['session_id'] = 2
        seen[0] = True
        return value
    monkeypatch.setattr(native, 'desktop_context', desktop)
    monkeypatch.setattr(native, 'default_desktop', lambda _: None)
    monkeypatch.setattr(native, 'local_process_session', lambda _: 1)
    monkeypatch.setattr(native, 'local_session_active', lambda _: True)
    monkeypatch.setattr(native, 'visible_windows', lambda _: {20: 10, 21: 11})
    monkeypatch.setattr(native, 'security_process_names', lambda *_a, **_kw: {name: [] for name in native.SECURITY_PROCESSES})
    monkeypatch.setattr(native.passive, 'native_window', lambda *_a, **_kw: pytest.fail('no background UIA'))
    api = SimpleNamespace()
    api.GetAncestor = lambda hwnd, _: hwnd
    api.GetWindow = lambda hwnd, _: 999 if hwnd == 21 and mutation == 'hidden-owner' else 0
    api.GetParent = lambda _: 0
    api.IsWindowEnabled = lambda _: True
    def pid_for_link(hwnd, pointer):
        ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD))[0] = {20: 10, 21: 11, 999: 10}[hwnd]
        return 0 if mutation == 'link-read-failed' else 12
    api.GetWindowThreadProcessId = pid_for_link
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *_a, **_kw: api, raising=False)
    tracked = {10: {'binding': {'identity': {'pid': 10, 'creation': 30}, 'api': None, 'handle': None}}}
    if mutation in {'link-read-failed', 'desktop-change'}:
        with pytest.raises(RuntimeError):
            driver.snapshot({}, tracked)
    else:
        current = driver.snapshot({}, tracked)
        if mutation == 'hidden-owner':
            assert current['related_pids'][21] == {10, 11}
            with pytest.raises(RuntimeError, match='target-popup-rejected'):
                owned.target_policy(current, {20: {'pid': 10}}, tracked)
        else:
            owned.target_policy(current, {20: {'pid': 10}}, tracked)


def test_old_intake_and_wrong_product_source_cannot_enter_new_native_scope(tmp_path):
    for context in ({"version": owned.PRODUCT_VERSION},
                    {"version": owned.PRODUCT_VERSION, "product_source": {"commit": "c" * 40, "tree": "d" * 40}}):
        with pytest.raises(RuntimeError, match="product candidate"):
            qa.functional_native_flow(context, {}, tmp_path, SOURCE, 0, {}, [], scope="owned-product")


def test_current_unbound_and_expired_inputs_start_no_native_product(tmp_path, monkeypatch):
    monkeypatch.setattr(qa.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("no unbound/expired product launch"))
    context = {"version": owned.PRODUCT_VERSION, "product_source": dict(owned.PRODUCT_SOURCE),
               "valid_until_utc": (datetime.now(UTC) + timedelta(minutes=30)).isoformat()}
    with pytest.raises(KeyError, match="signed_input"):
        qa.functional_native_flow(context, {}, tmp_path, SOURCE, 0, {}, [], scope="owned-product")
    context['valid_until_utc'] = '2026-10-07T10:28:57Z'
    with pytest.raises(RuntimeError, match="product materials"):
        qa.functional_native_flow(context, {}, tmp_path, SOURCE, 0, {}, [], scope="owned-product")


def test_bind_subsecond_deadline_starts_zero_children(cli_driver, monkeypatch):
    driver, _state, target = cli_driver
    binding = native.hold_owned_handle(10, Path(target['path']))
    proof = {key: target[key] for key in ('bytes','sha256')}
    monkeypatch.setattr(native, "run_json", lambda *_a, **_kw: pytest.fail("zero child budget"))
    with pytest.raises(RuntimeError, match="timed-out"):
        driver.bind(20, 10, (3, Path(target['path'])), proof, binding, {}, deadline=time.monotonic()+.1)


def test_bind_actual_json_success_after_caller_budget_is_not_accepted(cli_driver, monkeypatch):
    driver, _state, target = cli_driver
    original = native.run_json
    clock = [time.monotonic()]
    def late(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] += 30
        return result
    monkeypatch.setattr(native, 'run_json', late)
    monkeypatch.setattr(owned.time, 'monotonic', lambda: clock[0])
    binding = native.hold_owned_handle(10, Path(target['path']))
    with pytest.raises(RuntimeError, match='timed-out'):
        driver.bind(20, 10, (3, Path(target['path'])), {k:target[k] for k in ('bytes','sha256')}, binding, {}, deadline=clock[0]+10)
    assert not driver.targets


@pytest.mark.parametrize('change', ['pid', 'creation'])
def test_driver_held_generation_cannot_be_reused_after_actual_read(cli_driver, monkeypatch, change):
    driver, _state, target = cli_driver
    binding = native.hold_owned_handle(10, Path(target['path']))
    driver.bind(20, 10, (3, Path(target['path'])), {k:target[k] for k in ('bytes','sha256')}, binding, {})
    value = {'pid':10, 'creation':30, 'exited':False}
    value[change] += 1
    monkeypatch.setattr(native, 'read_owned_handle', lambda *_a,**_kw:value)
    with pytest.raises(RuntimeError, match='ownership-rejected'):
        driver.uia('get-value',10,'user-runtime',window=20)


def test_tool_change_after_actual_cli_output_cannot_be_accepted(cli_driver, monkeypatch):
    driver, _state, target = cli_driver
    binding = native.hold_owned_handle(10, Path(target['path']))
    driver.bind(20, 10, (3, Path(target['path'])), {k:target[k] for k in ('bytes','sha256')}, binding, {})
    original = qa.command
    def changed(*args,**kwargs):
        result = original(*args,**kwargs)
        driver.tool.write_bytes(driver.tool.read_bytes()+b'\n# drift')
        return result
    monkeypatch.setattr(qa,'command',changed)
    with pytest.raises(RuntimeError):
        driver.uia('get-value',10,'user-runtime',window=20)


def test_owned_summary_cannot_claim_success_without_all_stages_and_natural_cleanup(tmp_path, monkeypatch):
    stages = {"owner_binding": "passed"}
    bindings = {"owner_binding_sha256": "c" * 64}
    with pytest.raises(RuntimeError, match="Complete owned"):
        qa.write_functional_summary(tmp_path / "missing.json", SOURCE, bindings, stages, [],
                                    scope="owned-product", functional_passed=True)
    receipt = qa.write_functional_summary(tmp_path / "prepared.json", SOURCE, bindings, stages, [], scope="owned-product")
    report = json.loads((tmp_path / "prepared.json").read_bytes())
    assert report["schema"].endswith(".v2") and report["product_source"] == owned.PRODUCT_SOURCE
    assert not any(report[key] for key in ("functional_passed", "global_input_used", "release_qualified", "formal_trust_acceptance_qualified"))
    assert qa.digest(tmp_path / "prepared.json") == receipt["sha256"]
    monkeypatch.setattr(qa.cloud_dev, 'check_source', lambda **_:None)
    result = qa.check_safe_functional_summary(tmp_path/'prepared.json', receipt['sha256'], SOURCE)
    assert result['safe_public_summary'] and not result['qualified']


@pytest.mark.parametrize('case', ['focused-ok', 'canonical', 'titlebar', 'focused-unknown',
    'real-error', 'cleanup-error', 'real-modal', 'root-unsupported'])
def test_progress_real_native_window_com_reader_and_descendant_policy(monkeypatch, tmp_path, case):
    """Real native_window/root_uia/VARIANT/walker/classifier; COM/Win32 facts synthetic."""
    import ctypes

    from test_cloud_windows_coherent_body_native import BodyCOM

    passive = native.passive
    class TaskCOM(BodyCOM):
        def read(self, node, identifier, ignore_defaults, variant):
            index = self.node_index[node]
            if identifier in {30005, 30001}:
                return super().read(node, identifier, ignore_defaults, variant)
            self.events.append(('read', index, identifier, ignore_defaults))
            ctypes.memset(variant, 0, 24)
            key, kind = next((key, kind) for key, (value, kind) in passive.PROPERTIES.items() if value == identifier)
            tag = ctypes.c_uint16.from_address(variant)
            if ((index and case in {'canonical', 'titlebar', 'real-error', 'cleanup-error'} or not index and case == 'root-unsupported')
                    and key in {'is_modal', 'is_dialog', 'window_pattern'}):
                tag.value = 13
                return -2147467259 if case == 'real-error' and index == 1 else 0
            tag.value = 3 if kind is int else 11
            if kind is int:
                value = {'pid':42, 'native_hwnd':100 if index == 0 else 50 if index == 4 else 0,
                    'control_type_id':{0:50032,1:50020,2:50020,3:50012,4:50000,5:50037}[index]}[key]
                ctypes.c_int32.from_address(variant+8).value = value
            else:
                value = (key == 'enabled' or key in {'is_modal','is_dialog','window_pattern'} and index == 0
                    or key == 'keyboard_focus' and index == 4 or key == 'is_modal' and index == 1 and case == 'real-modal')
                ctypes.c_int16.from_address(variant+8).value = -1 if value else 0
            return 0
        def clear(self, variant):
            tag = ctypes.c_uint16.from_address(ctypes.cast(variant, ctypes.c_void_p).value).value
            result = super().clear(variant)
            return -2147467259 if case == 'cleanup-error' and tag == 13 else result
    com = TaskCOM(monkeypatch, nodes=5 if case == 'titlebar' else 4)
    for index, text in enumerate(['CostFlow Update','Installing Update','Updating to version 2.4.7-rc.1, please wait...','',
                                  'Install' if case == 'focused-unknown' else 'OK',''][:com.count+1]):
        com.names[index] = ctypes.create_unicode_buffer(text)
    def classname(_h,out,_size):
        out.value='#32770'
        return len(out.value)
    def locale(out,_size):
        out.value='en-US'
        return len(out.value)+1
    def pid(_h,pointer):
        ctypes.cast(pointer,ctypes.POINTER(ctypes.c_uint32))[0]=42
        return 7
    api = SimpleNamespace(GetClassNameW=classname,GetAncestor=lambda *_:100,GetParent=lambda hwnd:40 if hwnd==50 else 0,
        GetDlgItem=lambda *_:50,GetWindowThreadProcessId=pid,GetUserDefaultLocaleName=locale,
        IsChild=lambda root,hwnd:root==100 and hwnd==50,IsWindowVisible=lambda *_:True,IsWindowEnabled=lambda *_:True)
    monkeypatch.setattr(ctypes, 'WinDLL', lambda name, **_:com.ole if name=='ole32' else com.auto if name=='oleaut32' else api)
    monkeypatch.setattr(passive,'geometry',lambda _: {})
    monkeypatch.setattr(native,'gui_target_native_identity',lambda *_:('synthetic held identity',))
    identity = (1, tmp_path/'Update.exe')
    proof = {'bytes':3874440,'sha256':'3efb777551ccb3c9bdfbde6eadee65cfd35e9abaa1cdffd776242f139212ebde'}
    if case in {'focused-ok','canonical','titlebar'}:
        result = owned.progress_root_facts(100,42,identity,proof,{}, {}, time.monotonic()+12)
        assert result['uia']['body']['complete'] and result['uia']['descendant_scan']['input_policy']=='no-global-input'
        assert result['uia']['body']['rows'][3]['properties']['keyboard_focus'] is True
        assert all(event[3] == 1 for event in com.events if event[0]=='read')  # ignoreDefaultValue=True
    else:
        with pytest.raises(owned.capability.Refusal):
            owned.progress_root_facts(100,42,identity,proof,{}, {}, time.monotonic()+12)
    assert {event[1] for event in com.events if event[0]=='release'} >= {0,'walker','automation'}

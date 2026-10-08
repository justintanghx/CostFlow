"""Synthetic Win32/COM boundaries, real fixture state/reader/classifier/CLI JSON. No native run."""

import copy
import ctypes
import io
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_cloud_windows_coherent_body_native import BodyCOM, Call

from scripts import cloud_windows_owned_product as owned
from scripts import cloud_windows_uia_capability as probe

SOURCE = {"commit": "a"*40, "tree": "b"*40}
PID, HWND, SENTINEL = 42, 100, 200
FIRST_FAILURE = Path(probe.ROOT)/"tests/fixtures/cloud_windows_taskdialog_37721491267/safe-summary.json"


def matched_mapping():
    return dict.fromkeys(("present","owner_matches","direct_lookup_present","candidate_unique","child_matches","root_matches","visible","enabled","stable"),True) | {"reason":"matched"}


def completed_termination():
    return {"close_requested":True,"cancel_callback":True,"destroyed":True,"failed":False,"hresult":0,"button":"cancel"}


class FixtureUser:
    def __init__(self):
        self.calls = []
    def SendMessageW(self, *args):
        self.calls.append(("send", *args))
        if args[1] == 0x466 and hasattr(self,"callback"):
            return self.callback(args[0],2,args[2],args[3],0)
        return 0
    def CreateWindowExW(self, *args):
        self.calls.append(("create", *args))
        return SENTINEL
    def EndDialog(self, *args):
        self.calls.append(("end", *args))
        return 1
    def IsWindowVisible(self, *_):
        return True


def test_real_config_abi_and_three_phase_callback_have_no_observer_actions():
    callback = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_ssize_t)(lambda *_: 0)
    config = probe.taskdialog_config(callback)
    assert ctypes.sizeof(config) == (160 if ctypes.sizeof(ctypes.c_void_p) == 8 else 96)
    assert type(config).hwndParent.offset == 4  # SDK pack(1), not platform-default padding.
    assert config.dwFlags == 0x01000a00 and config.pszMainIcon == 0xfffd
    assert not any((config.hwndParent,config.hInstance,config.dwCommonButtons,config.cButtons,config.pButtons,
                    config.nDefaultButton,config.cRadioButtons,config.pRadioButtons,config.cxWidth))
    user, events = FixtureUser(), []
    state = probe.TaskDialogFixtureState(user, events.append, time.monotonic()+10)
    user.callback = state.callback
    state.callback(HWND,0,0,0,0)
    assert events == []  # Do not publish TDN_CREATED before visibility is established.
    state.callback(HWND,4,0,0,0)
    for command in ("marquee", "queue-close"):
        state.commands.put_nowait(command)
        state.callback(HWND,4,0,0,0)
    assert [e["phase"] for e in events] == list(probe.TASK_PHASES)
    assert events[-1]["sentinel"] == SENTINEL and state.close_queued and not state.consumed
    assert not any(call[0] == "end" for call in user.calls)
    state.commands.put_nowait("release-close")
    assert not state.consumed  # Queue is consumed by TDN_TIMER, never by the observer.
    state.callback(HWND,4,0,0,0)
    assert state.consumed and state.cancel_callback and not state.close_inflight and not state.destroyed
    assert user.calls[-1] == ("send",HWND,0x466,2,0)
    state.callback(HWND,5,0,0,0)
    assert state.destroyed and not state.failed
    assert [c[2] for c in user.calls if c[0] == "send"] == [0x469,0x46a,0x467,0x46b,0x466]
    assert next(c for c in user.calls if c[0] == "create")[1] == 0x08000000  # NOACTIVATE sentinel.


@pytest.mark.parametrize("case", ["early-close", "unknown-command", "external-ok", "deadline"])
def test_fixture_real_callback_rejects_out_of_order_external_input_and_timeout(case):
    user = FixtureUser()
    state = probe.TaskDialogFixtureState(user, lambda _: None, time.monotonic()+10)
    state.callback(HWND,0,0,0,0)
    state.callback(HWND,4,0,0,0)
    if case == "external-ok":
        assert state.callback(HWND,2,1,0,0) == 1
    elif case == "deadline":
        state.deadline = 0
        state.callback(HWND,4,0,0,0)
    else:
        state.commands.put_nowait("release-close" if case == "early-close" else "PRIVATE SID /secret")
        state.callback(HWND,4,0,0,0)
    assert state.failed and not state.consumed


def test_fixture_receiver_finish_returns_without_another_blocking_read():
    class Stream:
        def __init__(self):
            self.lines = iter((b"marquee\n", b"queue-close\n", b"release-close\n", b"finish\n"))
        def readline(self, cap):
            assert cap == 65
            return next(self.lines)  # A fifth read would mark the receiver failed.
    state = probe.TaskDialogFixtureState(FixtureUser(),lambda _:None,time.monotonic()+10)
    receiver = threading.Thread(target=probe.taskdialog_receive,args=(state,Stream()))
    receiver.start()
    probe.taskdialog_join_receiver(receiver,state.deadline)
    assert not receiver.is_alive() and not state.failed
    assert [state.commands.get_nowait() for _ in range(4)] == ["marquee","queue-close","release-close","finish"]


@pytest.mark.parametrize("case",["expired","late-join","still-alive"])
def test_fixture_receiver_join_shares_deadline_and_rejects_nonterminal(monkeypatch,case):
    clock, calls = [10.1 if case == "expired" else 8.0], []
    monkeypatch.setattr(probe.time,"monotonic",lambda:clock[0])
    def join(timeout):
        calls.append(timeout)
        if case == "late-join":
            clock[0] = 10.1
    receiver = SimpleNamespace(join=join,is_alive=lambda:case == "still-alive")
    with pytest.raises(probe.Refusal,match="cleanup-failed" if case == "still-alive" else "timed-out"):
        probe.taskdialog_join_receiver(receiver,10)
    assert calls == ([] if case == "expired" else [2])


def install_com_facts(monkeypatch, image, case="normal"):
    """Only process/Win32/COM/file-path facts are synthetic. Retain real native reader."""
    native, passive = probe.native, probe.native.passive
    native_rows = json.loads(FIRST_FAILURE.read_bytes())["observations"]["determinate"]["dialog"]["nodes"] if case.startswith("native-") else None
    fixed_names = dict(zip(("title","heading","content","sentinel","empty","idok"),(*probe.TASK_TEXT,"","OK"),strict=True))
    class TaskCOM(BodyCOM):
        def first(self, walker, parent, output):
            if native_rows is None:
                return super().first(walker,parent,output)
            index = self.node_index[parent]
            output.contents.value = self.elements[1 if index == 0 else 2] if index in {0,1} else None
            return 0
        def sibling(self, walker, node, output):
            if native_rows is None:
                return super().sibling(walker,node,output)
            index = self.node_index[node]
            output.contents.value = self.elements[9 if index == 1 else index+1] if index in range(1,8) else None
            return 0
        def read(self, node, identifier, ignore_default, variant):
            index = self.node_index[int(node)]
            key = next((k for k,(number,_) in passive.PROPERTIES.items() if number == identifier),None)
            if key is None:
                return super().read(node,identifier,ignore_default,variant)
            self.events.append(("read",index,identifier,ignore_default))
            tag = ctypes.c_uint16.from_address(variant)
            if native_rows is not None:
                observed = native_rows[index]
                if key in observed["property_errors"]:
                    tag.value = 13
                    return -2147467259 if case == "native-root-error" and index == 0 and key == "offscreen" else 0
                if case == "native-extra-error" and index == 0 and key == "enabled":
                    tag.value = 13
                    return 0
                kind = passive.PROPERTIES[key][1]
                tag.value = 3 if kind is int else 11
                if kind is int:
                    value = PID if key == "pid" else observed[key] if key == "control_type_id" else HWND if index == 0 else 50 if index == 8 else 60+index if observed["native_handle_present"] else 0
                    ctypes.c_int32.from_address(variant+8).value = value
                else:
                    ctypes.c_int16.from_address(variant+8).value = -1 if observed[key] else 0
                return 0
            if case == "canonical" and index and key in {"is_modal","is_dialog","window_pattern"}:
                tag.value = 13
                return 0
            kind = passive.PROPERTIES[key][1]
            tag.value = 3 if kind is int else 11
            if kind is int:
                value = {"pid":PID, "native_hwnd":HWND if index == 0 else 50 if index == 4 and case != "idok-missing" else 0,
                    "control_type_id":{0:50032,1:50020,2:50020,3:50012,4:50000}[index]}[key]
                if case == "unknown-control" and index == 3 and key == "control_type_id":
                    value = 50005
                ctypes.c_int32.from_address(variant+8).value = value
            else:
                value = (key == "enabled" or index == 0 and key in {"window_pattern","is_modal","is_dialog"}
                         or index == 4 and key == "keyboard_focus" and case != "unfocused")
                ctypes.c_int16.from_address(variant+8).value = -1 if value else 0
            return 0
    task = TaskCOM(monkeypatch,nodes=9 if native_rows else 4)
    names = [fixed_names.get(row["name"],"synthetic information icon") for row in native_rows] if native_rows else (*probe.TASK_TEXT[:3], "", "Install" if case == "unknown-button" else "OK")
    for index, name in enumerate(names):
        task.names[index] = ctypes.create_unicode_buffer(name)
    # Actual root_uia/walker also read the fixture's second STATIC root, zero descendants.
    sentinel = BodyCOM(monkeypatch,nodes=0)
    sentinel.names[0] = ctypes.create_unicode_buffer(probe.TASK_TEXT[3])
    original_read = sentinel.read
    def sentinel_read(node, identifier, ignore_default, variant):
        key = next((k for k,(number,_) in passive.PROPERTIES.items() if number == identifier),None)
        if key is None:
            return original_read(node,identifier,ignore_default,variant)
        kind = passive.PROPERTIES[key][1]
        ctypes.c_uint16.from_address(variant).value = 3 if kind is int else 11
        if kind is int:
            ctypes.c_int32.from_address(variant+8).value = {"pid":PID,"native_hwnd":SENTINEL,"control_type_id":50020}[key]
        else:
            ctypes.c_int16.from_address(variant+8).value = -1 if key == "enabled" else 0
        return 0
    sentinel.reader = ctypes.CFUNCTYPE(ctypes.c_int32,ctypes.c_void_p,ctypes.c_int32,ctypes.c_int32,ctypes.c_void_p)(sentinel_read)
    sentinel.held.append(sentinel.reader)
    # Replace only the low synthetic element's COM vtable property getter.
    ctypes.cast(sentinel.elements[0],ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents[11] = ctypes.cast(sentinel.reader,ctypes.c_void_p)
    active = [task]
    task.auto.SysStringLen = Call(lambda pointer:active[0].string_length(pointer))
    callback = ctypes.CFUNCTYPE
    def element(_automation,window,out):
        active[0] = sentinel if window == SENTINEL else task
        out.contents.value = active[0].elements[0]
        return 0
    automation = task.table({2:callback(ctypes.c_uint32,ctypes.c_void_p)(lambda _:0),
        6:callback(ctypes.c_int32,ctypes.c_void_p,ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p))(element),
        16:callback(ctypes.c_int32,ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p))(
            lambda _,out:setattr(out.contents,"value",active[0].walker) or 0),
        53:task.checker})
    task.automation = automation
    proof = native.python_image(str(image))
    def owner(_window,pointer):
        ctypes.cast(pointer,ctypes.POINTER(ctypes.c_uint32))[0] = PID+(case == "wrong-pid" or case in {"idok-owner-mismatch","native-wrong-owner"} and _window == 50)
        return 0 if case == "idok-owner-unavailable" and _window == 50 else 7
    def classname(window,out,_size):
        out.value = "STATIC" if window == SENTINEL else "#32770"
        return len(out.value)
    parent_reads = [0]
    def parent(window):
        parent_reads[0] += window == 50
        return 77+(case == "native-unstable" and parent_reads[0] > 1) if window == 50 else 0
    user = SimpleNamespace(IsWindow=Call(lambda *_:1),IsWindowVisible=Call(lambda window:not(case == "native-hidden" and window == 50)),
        IsWindowEnabled=Call(lambda window:not(case == "native-disabled" and window == 50)),
        IsChild=Call(lambda root,window:case != "native-no-child" and root == HWND and window == 50),
        GetWindowThreadProcessId=Call(owner),GetClassNameW=Call(classname),GetDlgItem=Call(lambda *_:51 if case == "native-lookup-mismatch" else 0 if case == "idok-missing" or native_rows else 50),
        GetAncestor=Call(lambda window,*_:HWND+(case == "native-wrong-root") if window == 50 else window),GetParent=Call(parent))
    reads = [0]
    def times(_handle,creation,exited,_kernel,_user):
        reads[0] += 1
        creation._obj.low = 100+(case == "reuse" and reads[0] > 2)
        creation._obj.high = 0
        exited._obj.low = exited._obj.high = 0
        return 1
    def path(_handle,_flags,out,count):
        out.value = str(image)
        count._obj.value = len(out.value)
        return 1
    kernel = SimpleNamespace(OpenProcess=Call(lambda *_:901),CloseHandle=Call(lambda *_:case != "cleanup"),
        GetProcessId=Call(lambda *_:PID),GetProcessTimes=Call(times),QueryFullProcessImageNameW=Call(path))
    monkeypatch.setattr(ctypes,"WinDLL",lambda name,**_:task.ole if name == "ole32" else task.auto if name == "oleaut32"
                        else kernel if name == "kernel32" else user,raising=False)
    monkeypatch.setattr(passive,"geometry",lambda _: {})
    monkeypatch.setattr(native,"local_image_path",lambda path:Path(path))
    monkeypatch.setattr(native,"default_desktop",lambda _:None)
    monkeypatch.setattr(native,"desktop_context",lambda:{"synthetic_default_desktop":True})
    import psutil
    def process(pid):
        return SimpleNamespace(is_running=lambda:True,create_time=lambda:1 if pid == PID else 0.5,
            exe=lambda:str(image),ppid=lambda:50 if pid == PID else 40)
    monkeypatch.setattr(psutil,"Process",process)
    return task, proof


@pytest.mark.parametrize("case",["normal","unfocused","canonical","unknown-control","unknown-button","wrong-pid","reuse",
                                "idok-missing","idok-owner-unavailable","idok-owner-mismatch"])
def test_actual_native_reader_held_identity_shared_classifier_and_safe_tree(monkeypatch,tmp_path,case):
    image = tmp_path/"python.exe"
    image.write_bytes(b"synthetic image only, not a native executable")
    task, proof = install_com_facts(monkeypatch,image,case)
    binding = probe.native.hold_owned_handle(PID,image)
    if case in {"wrong-pid","reuse"}:
        with pytest.raises(probe.native.InfrastructureFailure):
            probe.taskdialog_observe(PID,HWND,0,(1,image),proof,binding,{},time.monotonic()+10)
    else:
        result = probe.taskdialog_observe(PID,HWND,SENTINEL,(1,image),proof,binding,{},time.monotonic()+10)
        probe.validate_taskdialog_observation(result)
        assert result["classified"] is (case not in {"unknown-control","unknown-button","idok-missing","idok-owner-unavailable","idok-owner-mismatch"})
        reason = "candidate-rejected" if case in {"idok-missing","unknown-button"} else case.removeprefix("idok-") if case.startswith("idok-") else "matched"
        assert result["idok_mapping"]["reason"] == reason
        assert result["idok_mapping"]["present"] is (case not in {"idok-missing","unknown-button"})
        assert len(result["dialog"]["nodes"]) == 5 and len(result["sentinel"]["nodes"]) == 1
        assert result["dialog"]["nodes"][-1]["keyboard_focus"] is (case != "unfocused")
        assert all(e[3] == 1 for e in task.events if e[0] == "read")
        report = {"source":SOURCE,"checks":dict.fromkeys(probe.TASK_CHECKS,True),"hashes":{"script":"c"*64,"python_image":"d"*64},
            "observations":{phase:dict(copy.deepcopy(result),sentinel=result["sentinel"] if phase == "close-queued" else None) for phase in probe.TASK_PHASES},
            "termination":completed_termination(),"status":"passed","checkpoint":"completed"}
        summary = probe.validate_taskdialog_summary(probe.taskdialog_safe_summary(report))
        assert summary["status"] == ("passed" if result["classified"] else "failed")
        assert summary["focused_idok_coverage"] == ("not-observed" if case in {"unfocused","unknown-button"} or case.startswith("idok-") else "observed")
        assert len(json.dumps(summary).encode()) < probe.TASK_CAP
        assert not any(word in json.dumps(summary) for word in (str(image), "Install", "pid\"", "hwnd", "#32770"))
    probe.native.close_owned_handle(binding)


def test_first_native_failure_is_preserved_exactly_without_promoting_results():
    import hashlib
    raw = FIRST_FAILURE.read_bytes()
    assert len(raw) == 6960 and hashlib.sha256(raw).hexdigest() == "91b86138ccd274304984bb0200fceec8598b728cad728aeb0e7f12d32e1eae0d"
    value = json.loads(raw)
    assert value["status"] == "failed" and value["checkpoint"] == "determinate"
    assert value["schema"] == "costflow.owned_taskdialog_compatibility.v1"
    assert value["forced_cleanup"] is True and value["checks"]["natural_exit"] is False
    assert value["observations"]["marquee"] is value["observations"]["close-queued"] is None


@pytest.mark.parametrize("case",["native-normal","native-no-child","native-wrong-root","native-wrong-owner","native-hidden","native-disabled",
                                "native-unstable","native-lookup-mismatch","native-root-error","native-extra-error"])
def test_observed_ten_node_structure_through_real_com_reader_and_binding(monkeypatch,tmp_path,case):
    """Actual safe structure, synthetic unrecorded names/handles/native relationships."""
    image = tmp_path/"python.exe"
    image.write_bytes(b"synthetic process image")
    task, proof = install_com_facts(monkeypatch,image,case)
    binding = probe.native.hold_owned_handle(PID,image)
    try:
        result = probe.taskdialog_observe(PID,HWND,0,(1,image),proof,binding,{},time.monotonic()+10)
        probe.validate_taskdialog_observation(result)
        assert len(result["dialog"]["nodes"]) == 10
        assert [node["depth"] for node in result["dialog"]["nodes"]] == [0,1,2,2,2,2,2,2,2,1]
        assert result["classified"] is (case in {"native-normal","native-lookup-mismatch"})
        assert result["idok_mapping"]["direct_lookup_present"] is (case == "native-lookup-mismatch")
        if case in {"native-normal","native-lookup-mismatch"}:
            assert result["idok_mapping"]["reason"] == "matched" and result["dialog"]["nodes"][8]["is_idok_handle"]
            assert probe.taskdialog_projected_contract(result)  # Same pure contract; no natural-exit/product claim.
        else:
            assert not probe.taskdialog_projected_contract(result)
        assert not any(word in json.dumps(result) for word in ('"pid"','"hwnd"',str(image),'synthetic information'))
        assert all(e[3] == 1 for e in task.events if e[0] == "read")
    finally:
        probe.native.close_owned_handle(binding)


@pytest.mark.parametrize("case",["extra-root","foreign-linked","hidden-linked","wrong-pid","security"])
def test_target_scoped_policy_rejects_unknown_roots_and_security(case):
    windows, roots = {HWND:PID,SENTINEL:PID,900:88}, {HWND,SENTINEL}
    relations = {window:(window,0,0) for window in windows}
    security = dict.fromkeys(probe.native.SECURITY_PROCESSES,[])
    def owners():
        return {w:{h:windows.get(h,PID if h == 799 else 88) for h in set(related)-{0}} for w,related in relations.items()}
    probe.taskdialog_scope(windows,PID,roots,relations,security,relation_pids=owners())
    if case == "extra-root":
        windows[800],relations[800] = PID,(800,0,0)
    elif case == "foreign-linked":
        relations[900] = (900,HWND,0)
    elif case == "hidden-linked":
        relations[900] = (900,799,0)
    elif case == "wrong-pid":
        windows[SENTINEL] = 99
    else:
        security["consent.exe"] = [99]
    with pytest.raises(probe.Refusal):
        probe.taskdialog_scope(windows,PID,roots,relations,security,relation_pids=owners())


@pytest.mark.parametrize("case",["normal","late-event","wrong-shape","wrong-phase"])
def test_real_event_json_and_budget(case):
    event = {"phase":"determinate","hwnd":HWND,"sentinel":0,"common_controls_v6":True}
    if case == "wrong-shape":
        event["secret"] = "PRIVATE SID"
    if case == "wrong-phase":
        event["phase"] = "marquee"
    import tempfile
    with tempfile.TemporaryFile() as stream:
        stream.write((json.dumps(event)+"\n").encode())
        stream.flush()
        if case == "normal":
            actual,_offset = probe.taskdialog_event(stream,SimpleNamespace(poll=lambda:None),0,"determinate",time.monotonic()+1)
            assert actual == event
        else:
            with pytest.raises(probe.Refusal):
                probe.taskdialog_event(stream,SimpleNamespace(poll=lambda:None),0,"determinate",0 if case == "late-event" else time.monotonic()+1)


@pytest.mark.parametrize("case",["normal","forced","close-failed","stdin-failed","timeout"])
def test_cleanup_is_exact_owned_and_budgeted(monkeypatch,case):
    calls = []
    def stop(_binding,timeout):
        assert 0 < timeout <= 5
        calls.append("stop")
        return case == "forced"
    def close(_binding):
        calls.append("close")
        if case == "close-failed":
            raise RuntimeError("PRIVATE SID /secret")
    def wait(timeout):
        assert 0 < timeout <= 5
        calls.append("wait")
        return 1 if case == "forced" else 0
    monkeypatch.setattr(probe.native,"stop_owned_handle",stop)
    monkeypatch.setattr(probe.native,"close_owned_handle",close)
    class Input(io.BytesIO):
        def close(self):
            super().close()
            if case == "stdin-failed":
                raise RuntimeError("PRIVATE stdin failure")
    child = SimpleNamespace(wait=wait,poll=lambda:0,stdin=Input(),kill=lambda:pytest.fail("never PID kill"))
    forced,cleaned = probe.taskdialog_cleanup(child,{"held":True},0 if case == "timeout" else time.monotonic()+15)
    assert "close" in calls and cleaned is (case not in {"close-failed","stdin-failed","timeout"})
    assert forced is (case == "forced")


def test_sensitive_unknown_properties_project_to_fixed_unknown():
    properties = {"control_type_id":50005,"pid":PID,"native_hwnd":333,"keyboard_focus":True}
    errors = {"is_dialog":{"hresult":"PRIVATE TOKEN", "predicate":"/secret/SID", "cleanup":["SECRET API BODY"]}}
    node = probe.taskdialog_node(properties,errors,{"state":"measured","text":"PRIVATE receipt /secret"},1,PID,HWND,50)
    assert node["name"] == "unknown" and node["property_errors"]["is_dialog"] == {
        "predicate":"unknown","hresult":None,"cleanup_failed":True}
    assert not any(v in json.dumps(node) for v in ("PRIVATE", "SECRET", "/secret", "333"))


def test_actual_cli_routes_only_new_mode_and_linux_cannot_run_native(monkeypatch,tmp_path,capsys):
    monkeypatch.setattr(sys,"argv",[str(Path(probe.__file__)),"run-taskdialog","--source-commit",SOURCE["commit"],
        "--source-tree",SOURCE["tree"],"--output",str(tmp_path/"not-created"),"--confirm",probe.TASK_CONFIRM])
    with pytest.raises(probe.Refusal,match="host-rejected"):
        probe.main()
    assert not (tmp_path/"not-created").exists() and capsys.readouterr().out == ""


def test_product_source_and_proof_gates_still_precede_shared_classifier(monkeypatch,tmp_path):
    monkeypatch.setattr(owned,"taskdialog_metadata_contract",lambda *_a,**_k:pytest.fail("bad source reaches metadata"))
    with pytest.raises(probe.Refusal):
        owned.progress_root_facts(HWND,PID,(1,tmp_path/"python.exe"),{}, {}, {},time.monotonic()+10)


@pytest.mark.parametrize("case",["normal","queued-overlap","unknown-button","source-drift","receipt-drift","cleanup","timeout","runpy-normal","runpy-unknown-button",
                                "idok-missing","idok-owner-unavailable","idok-owner-mismatch","native-normal"])
def test_real_private_child_cli_json_consumer_and_reader_boundary(monkeypatch,tmp_path,case):
    """A real Linux child executes actual taskdialog-read routing, native reader and classifier.

    The child installs only synthetic Win32/COM/process/Git facts. This is not Win32 execution.
    """
    image = tmp_path/"python.exe"
    image.write_bytes(b"synthetic held image")
    site = tmp_path/"venv"/"Lib"/"site-packages"
    site.mkdir(parents=True)
    root = Path(probe.__file__).resolve().parents[1]
    program = '''
import builtins,json,os,subprocess,sys,time
from pathlib import Path
from types import SimpleNamespace
sys.path[:0]=[ROOT,str(Path(ROOT)/'tests'),SITE]
from pytest import MonkeyPatch
from test_cloud_windows_taskdialog_capability import install_com_facts,probe,SOURCE
m=MonkeyPatch();install_com_facts(m,Path(IMAGE),'unknown-button' if CASE in {'unknown-button','runpy-unknown-button'} else CASE if CASE=='cleanup' or CASE.startswith(('idok-','native-')) else 'normal')
import psutil
old=psutil.Process
expected=[IMAGE,'-I','-S','-B','-c',probe.BOOTSTRAP,SITE,str(Path(probe.__file__).resolve()),'taskdialog-fixture']
parent=[str(Path(SITE).parent.parent/'Scripts/python.exe'),str(Path(probe.__file__).resolve()),'run-taskdialog',
 '--source-commit',SOURCE['commit'],'--source-tree',SOURCE['tree'],'--output',
 str(Path(os.environ['RUNNER_TEMP'])/'costflow-taskdialog-capability'),'--confirm',probe.TASK_CONFIRM]
def process(pid):
 p=old(pid);p.cmdline=lambda:expected if pid==42 else parent;return p
psutil.Process=process
probe.sys=SimpleNamespace(platform='win32',_base_executable=IMAGE)
probe.os=SimpleNamespace(name='nt',environ=os.environ,getpid=lambda:51,getppid=lambda:50)
def git_run(arguments,**options):
 assert arguments[0]=='git'
 value=SOURCE['commit'] if arguments[-1]=='HEAD' else SOURCE['tree'] if arguments[-1]=='HEAD^{tree}' else ''
 if CASE=='source-drift' and arguments[-1]=='HEAD':value='e'*40
 options['stdout'].write((value+'\\n' if value else '').encode())
 return SimpleNamespace(returncode=0)
probe.subprocess.run=git_run
if CASE=='receipt-drift':
 original=builtins.print
 def print_changed(raw,**options):
  value=json.loads(raw)
  if value.get('schema')==probe.TASK_SCHEMA:value['source']['commit']='f'*40
  original(json.dumps(value),**options)
 builtins.print=print_changed
if CASE=='timeout':time.sleep(1)
sys.argv=sys.argv[2:]
try:
 if CASE.startswith('runpy-'):
  import runpy
  original_import=builtins.__import__
  fake_sys=SimpleNamespace(**vars(sys));fake_sys.platform='win32';fake_sys._base_executable=IMAGE
  fake_os=probe.os
  def native_import(name,globals=None,locals=None,fromlist=(),level=0):
   if globals and globals.get('__name__')=='__main__' and name in {'sys','os'}:
    return fake_sys if name=='sys' else fake_os
   return original_import(name,globals,locals,fromlist,level)
  builtins.__import__=native_import
  runpy.run_path(probe.__file__,run_name='__main__')
 else:raise SystemExit(probe.main())
except Exception:
 print(json.dumps({'capability_entry':'failed','failure_code':'operation-failed'}),flush=True)
 raise SystemExit(1)
'''
    program = "ROOT="+repr(str(root))+"\nSITE="+repr(str(probe.sysconfig.get_path('purelib')))+"\nIMAGE="+repr(str(image))+"\nCASE="+repr(case)+"\n"+program
    # Runtime import site differs from the synthetic Windows fixture site; only argv facts use it.
    program = program.replace("SITE,str(Path(probe.__file__).resolve()),'taskdialog-fixture'", repr(str(site))+",str(Path(probe.__file__).resolve()),'taskdialog-fixture'")
    program = program.replace("Path(SITE).parent.parent/'Scripts/python.exe'", "Path("+repr(str(site))+").parent.parent/'Scripts/python.exe'")
    monkeypatch.setenv("GITHUB_ACTIONS","true")
    monkeypatch.setenv("GITHUB_SHA",SOURCE["commit"])
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT","1")
    monkeypatch.setenv("RUNNER_TEMP",str(tmp_path))
    argv = (sys.executable,"-I","-S","-B","-c",program,str(site),str(Path(probe.__file__)),"taskdialog-fixture")
    request = {"source":SOURCE,"target":{"pid":PID,"hwnd":HWND,"sentinel":SENTINEL if case == 'queued-overlap' else 0,"creation":100}}
    deadline = time.monotonic()+(0.08 if case == "timeout" else 10)
    if case == "timeout":
        with pytest.raises(subprocess.TimeoutExpired):
            probe.taskdialog_read_command(argv,request,deadline)
    elif case in {"source-drift","receipt-drift","cleanup"}:
        with pytest.raises(probe.Refusal):
            probe.taskdialog_read_command(argv,request,deadline)
    else:
        result = probe.taskdialog_read_command(argv,request,deadline)
        assert result["classified"] is (case not in {"unknown-button","runpy-unknown-button","idok-missing","idok-owner-unavailable","idok-owner-mismatch"})
        assert (result["sentinel"] is not None) is (case == "queued-overlap")
        assert len(result["dialog"]["nodes"]) == (10 if case == "native-normal" else 5)
        reason = "candidate-rejected" if case in {"idok-missing","unknown-button","runpy-unknown-button"} else case.removeprefix("idok-") if case.startswith("idok-") else "matched"
        assert result["idok_mapping"]["reason"] == reason
        assert not any(word in json.dumps(result) for word in (str(image),'"pid"','"hwnd"','#32770'))


def test_last_source_command_cannot_finish_late_as_passed(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(probe.time,"monotonic",lambda:now[0])
    calls = []
    def git(arguments,**options):
        calls.append(options['timeout'])
        value = SOURCE['commit'] if arguments[-1] == 'HEAD' else SOURCE['tree'] if arguments[-1] == 'HEAD^{tree}' else ''
        options['stdout'].write((value+'\n' if value else '').encode())
        if len(calls) == 3:
            now[0] = 100.1
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(probe.subprocess,"run",git)
    report = {'checks':{'source_bound':True}}
    with pytest.raises(probe.Refusal,match='timed-out'):
        probe.complete_source_check(report,SOURCE['commit'],SOURCE['tree'],100)
    assert calls == [12,12,12] and report['checks']['source_bound'] is False and 'status' not in report


@pytest.mark.parametrize('case',['missing-stage','forced','product-claim','extra-node-key','numeric-bool','unknown-code'])
def test_strict_report_never_qualifies_product_or_skips_a_stage(case):
    raw = synthetic_report()
    summary = probe.validate_taskdialog_summary(probe.taskdialog_safe_summary(raw))
    assert summary['status'] == 'passed' and summary['fixture_only'] and not summary['product'] and not summary['release']
    if case == 'missing-stage':
        raw['observations'].pop('marquee')
        assert probe.taskdialog_safe_summary(raw)['status'] == 'failed'
    elif case == 'forced':
        raw['forced_cleanup'] = True
        assert probe.taskdialog_safe_summary(raw)['status'] == 'failed'
    elif case == 'unknown-code':
        raw['failure_code'] = 'PRIVATE receipt /secret'
        result = probe.taskdialog_safe_summary(raw)
        assert result['failure_code'] == 'operation-failed' and 'PRIVATE' not in json.dumps(result)
    else:
        if case == 'product-claim':
            summary['product'] = True
        elif case == 'numeric-bool':
            summary['fixture_only'] = 1
        else:
            summary['observations']['determinate']['dialog']['nodes'][0]['PID'] = 'PRIVATE'
        with pytest.raises(probe.Refusal):
            probe.validate_taskdialog_summary(summary)


def synthetic_report():
    def props(kind,handle,root=False):
        return {'control_type_id':kind,'pid':PID,'native_hwnd':handle,'enabled':True,'offscreen':False,
            'is_modal':root,'is_dialog':root,'window_pattern':root,'keyboard_focus':False}
    def node(kind,handle,text,depth):
        return probe.taskdialog_node(props(kind,handle,depth == 0 and handle == HWND),{},
            {'state':'measured','text':text},depth,PID,HWND if handle != SENTINEL else SENTINEL,50 if handle != SENTINEL else 0)
    nodes = [node(50032,HWND,probe.TASK_TEXT[0],0),node(50020,0,probe.TASK_TEXT[1],1),
        node(50020,0,probe.TASK_TEXT[2],1),node(50012,0,'',1),node(50000,50,'OK',1)]
    def tree(rows):
        return {'readable':True,'complete':True,'text_complete':True,'readonly_policy':True,'warning_text':False,
            'root_owner_matches':True,'nodes':rows}
    dialog, sentinel = tree(nodes), tree([node(50020,SENTINEL,probe.TASK_TEXT[3],0)])
    return {'source':SOURCE,'checks':dict.fromkeys(probe.TASK_CHECKS,True),'hashes':{'script':'c'*64,'python_image':'d'*64},
        'observations':{phase:{'dialog':copy.deepcopy(dialog),'sentinel':copy.deepcopy(sentinel) if phase == 'close-queued' else None,
            'classified':True,'idok_mapping':matched_mapping()}
            for phase in probe.TASK_PHASES},'termination':completed_termination(),'status':'passed','checkpoint':'completed'}


@pytest.mark.parametrize('case',['late-write','first-error','report-limit'])
def test_real_report_fsync_readback_cap_and_final_budget_preserve_failure(monkeypatch,tmp_path,capsys,case):
    report = synthetic_report()
    clock = [0.0]
    monkeypatch.setattr(probe.time,'monotonic',lambda:clock[0])
    if case == 'report-limit':
        for observation in report['observations'].values():
            for tree in (observation['dialog'],observation['sentinel']):
                if tree is not None:
                    tree['nodes'] = [tree['nodes'][0]]*129
    else:
        if case == 'first-error':
            report['failure_code'] = 'ownership-rejected'
        real_sync = probe.os.fsync
        def sync(fd):
            real_sync(fd)
            clock[0] = 100.1
        monkeypatch.setattr(probe.os,'fsync',sync)
    summary = probe.write_taskdialog_summary(tmp_path,report,100)
    raw = (tmp_path/'safe-summary.json').read_bytes()
    assert raw.decode() == capsys.readouterr().out and len(raw) <= probe.TASK_CAP
    assert probe.validate_taskdialog_summary(json.loads(raw)) == summary
    assert summary['status'] == 'failed'
    assert summary['failure_code'] == {'late-write':'timed-out','first-error':'ownership-rejected','report-limit':'report-limit'}[case]
    if case == 'report-limit':
        assert all(v is None for v in summary['observations'].values())  # Omission is failed, never a truncated full-tree pass.


def test_import_and_parse_time_consumes_work_budget_before_launch(monkeypatch,tmp_path):
    monkeypatch.setattr(probe,'TASK_ENTRY_STARTED',0)
    monkeypatch.setattr(probe.time,'monotonic',lambda:85.1)
    monkeypatch.setattr(probe,'sys',SimpleNamespace(platform='win32'))
    monkeypatch.setattr(probe,'os',SimpleNamespace(name='nt',environ={'GITHUB_ACTIONS':'true','RUNNER_OS':'Windows',
        'RUNNER_ENVIRONMENT':'github-hosted','GITHUB_RUN_ATTEMPT':'1','GITHUB_SHA':SOURCE['commit'],
        'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/cloud/windows-owned-product-acceptance-20261007',
        'RUNNER_TEMP':str(tmp_path)}))
    with pytest.raises(probe.Refusal,match='timed-out'):
        probe.execute_taskdialog(SOURCE['commit'],SOURCE['tree'],str(tmp_path/'costflow-taskdialog-capability'),probe.TASK_CONFIRM)
    assert not (tmp_path/'costflow-taskdialog-capability').exists()


@pytest.mark.parametrize('case',['early-sentinel','dialog-sentinel','null-root','foreign-owner','unknown-child','unmeasured-name','warning','sentinel-unmeasured','sentinel-null-kind'])
def test_projected_claim_cannot_contradict_shared_classifier_or_phase_shape(case):
    report = synthetic_report()
    observation = report['observations']['close-queued']
    if case == 'early-sentinel':
        report['observations']['determinate']['sentinel'] = observation['sentinel']
    elif case == 'dialog-sentinel':
        observation['sentinel'] = copy.deepcopy(observation['dialog'])
    elif case == 'null-root':
        observation['dialog']['nodes'][0]['window_pattern'] = None
    elif case == 'foreign-owner':
        observation['dialog']['nodes'][-1]['pid_matches'] = False
    elif case == 'unknown-child':
        observation['dialog']['nodes'][-1]['control_type_id'] = 50005
    elif case == 'unmeasured-name':
        observation['dialog']['nodes'][-1]['name_measured'] = False
        observation['dialog']['nodes'][-1]['name'] = 'unknown'
    elif case == 'sentinel-unmeasured':
        observation['sentinel']['nodes'][0]['name_measured'] = False
        observation['sentinel']['nodes'][0]['name'] = 'unknown'
    elif case == 'sentinel-null-kind':
        observation['sentinel']['nodes'][0]['control_type_id'] = None
    else:
        observation['dialog']['warning_text'] = True
    assert observation['classified'] is True  # A self-assertion cannot make contradictory facts pass.
    summary = probe.validate_taskdialog_summary(probe.taskdialog_safe_summary(report))
    assert summary['status'] == 'failed' and summary['failure_code'] == 'operation-failed'


def test_fresh_runpy_module_refusal_identity_cannot_lose_public_rejection():
    import runpy
    namespace = runpy.run_path(probe.__file__,run_name='synthetic_taskdialog_scope')
    assert namespace['Refusal'] is not probe.Refusal
    report = synthetic_report()
    report['observations']['determinate']['dialog']['nodes'][-1]['control_type_id'] = 50005
    summary = namespace['taskdialog_safe_summary'](report)
    assert summary['status'] == 'failed' and summary['failure_code'] == 'operation-failed'


@pytest.mark.parametrize("case",["unknown-reason","wrong-type","extra-sensitive-key","missing-key","contradictory-classified",
    "missing-present","ambiguous-unique","candidate-owner","owner-unavailable-matches","state-accepted","unstable-accepted"])
def test_idok_mapping_schema_rejects_unknown_or_contradictory_fields(case):
    observation = synthetic_report()["observations"]["determinate"]
    mapping = observation["idok_mapping"]
    if case == "unknown-reason":
        mapping["reason"] = "PRIVATE SID /raw/path"
    elif case == "wrong-type":
        mapping["present"] = 1
    elif case == "extra-sensitive-key":
        mapping["hwnd"] = 123
    elif case == "missing-key":
        del mapping["owner_matches"]
    elif case == "contradictory-classified":
        mapping.update(present=False,owner_matches=False,reason="missing")
    else:
        observation["classified"] = False
        if case == "missing-present":
            mapping["reason"] = "missing"
        elif case == "ambiguous-unique":
            mapping.update({key:False for key in mapping if key != "reason"})
            mapping.update(reason="ambiguous",candidate_unique=True)
        elif case == "candidate-owner":
            mapping.update({key:False for key in mapping if key != "reason"})
            mapping.update(reason="candidate-rejected",candidate_unique=True,owner_matches=True)
        elif case == "owner-unavailable-matches":
            mapping["reason"] = "owner-unavailable"
        elif case == "state-accepted":
            mapping["reason"] = "state-rejected"
        else:
            mapping["reason"] = "unstable"
    with pytest.raises(probe.Refusal,match="properties-rejected"):
        probe.validate_taskdialog_observation(observation)


@pytest.mark.parametrize("reason",["relationship-rejected","state-rejected","unstable"])
def test_unbound_button_cannot_claim_focused_idok_coverage(reason):
    report = synthetic_report()
    for observation in report["observations"].values():
        observation["classified"] = False
        mapping = observation["idok_mapping"]
        mapping["reason"] = reason
        mapping[{"relationship-rejected":"child_matches","state-rejected":"visible","unstable":"stable"}[reason]] = False
        for node in observation["dialog"]["nodes"]:
            if node["is_idok_handle"]:
                node["keyboard_focus"] = True
    summary = probe.validate_taskdialog_summary(probe.taskdialog_safe_summary(report))
    assert summary["status"] == "failed" and summary["focused_idok_coverage"] == "not-observed"


def workflow_python(name):
    import yaml
    workflow = yaml.safe_load((probe.ROOT/".github/workflows/native-windows-capability.yml").read_text())
    step = next(row for row in workflow["jobs"]["capability"]["steps"] if row.get("name") == name or row.get("id") == name)
    return step["run"].split("@'\n",1)[1].split("\n'@",1)[0]


def test_workflow_locked_import_preflight_executes_actual_shared_modules():
    code = workflow_python("Minimal hash-locked setup without cache")
    child = subprocess.run([sys.executable,"-B","-c",code],cwd=probe.ROOT,stdin=subprocess.DEVNULL,
                           capture_output=True,timeout=12,check=False)
    assert child.returncode == 0, child.stderr.decode()


@pytest.mark.parametrize("case",["passed","classified-failed","missing-idok","wrong-source","extra-file","oversize","symlink","unknown-field"])
def test_workflow_actual_report_validation_archive_and_independent_verdict(tmp_path,case):
    """Run the actual workflow's Python consumers only; no fixture or native mode."""
    out = tmp_path/"costflow-taskdialog-capability"
    out.mkdir()
    value = synthetic_report()
    if case in {"classified-failed","missing-idok"}:
        value["observations"]["determinate"]["classified"] = False
        if case == "missing-idok":
            mapping = value["observations"]["determinate"]["idok_mapping"]
            mapping.update({key:False for key in mapping if key != "reason"})
            mapping["reason"] = "missing"
    value = probe.taskdialog_safe_summary(value)
    if case == "unknown-field":
        value["raw_path"] = "PRIVATE /path"
    raw = json.dumps(value).encode()+(b" "*probe.TASK_CAP if case == "oversize" else b"")
    path = out/"safe-summary.json"
    path.write_bytes(raw)
    if case == "extra-file":
        (out/"unexpected.txt").write_text("PRIVATE SID")
    if case == "symlink":
        target = tmp_path/"other.json"
        target.write_bytes(raw)
        path.unlink()
        path.symlink_to(target)
    env = dict(os.environ,RUNNER_TEMP=str(tmp_path),SOURCE_COMMIT="e"*40 if case == "wrong-source" else SOURCE["commit"],SOURCE_TREE=SOURCE["tree"])
    child = subprocess.run([sys.executable,"-B","-c",workflow_python("report")],cwd=probe.ROOT,env=env,
                           stdin=subprocess.DEVNULL,capture_output=True,timeout=12,check=False)
    archive = tmp_path/"costflow-taskdialog-safe.zip"
    if case not in {"passed","classified-failed","missing-idok"}:
        assert child.returncode != 0 and not archive.exists()
        return
    assert child.returncode == 0, child.stderr.decode()
    collected = json.loads(child.stdout)
    assert collected["report_collected"] is True and collected["fixture_only"] is True
    assert collected["product"] is collected["release"] is False
    assert collected["fixture_status"] == ("passed" if case == "passed" else "failed")
    assert not any(word in child.stdout.decode() for word in ('"pid"','hwnd',str(tmp_path),'PRIVATE'))
    with zipfile.ZipFile(archive) as package:
        assert package.namelist() == ["safe-summary.json"] and package.read("safe-summary.json") == raw
    # Exercise the pinned upload's one-file uncompressed envelope budget as well.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer,"w",compression=zipfile.ZIP_STORED) as package:
        package.writestr(archive.name,archive.read_bytes())
    assert len(buffer.getvalue()) <= 1024*1024
    verdict = subprocess.run([sys.executable,"-B","-c",workflow_python("Require fixture classification success independently of report collection")],
        cwd=probe.ROOT,env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=12,check=False)
    assert verdict.returncode == (0 if case == "passed" else 1)

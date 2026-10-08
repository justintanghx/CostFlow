"""Real private fixture CLI/IPC/return chain; lower Win32/process/Git facts are synthetic."""

import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_cloud_windows_coherent_body_native import Call
from test_cloud_windows_taskdialog_capability import synthetic_report

from scripts import cloud_windows_uia_capability as probe

HWND, SENTINEL = 100, 200
SOURCE = {"commit":"a"*40,"tree":"b"*40}


def install_fixture_native_facts(case, temporary):
    """Executed only in a Linux test child. No production bypass switch exists."""
    import psutil

    base, site = Path(sys._base_executable).resolve(), Path(temporary)/"fixture-venv/Lib/site-packages"
    site.mkdir(parents=True,exist_ok=True)
    parent_argv = [str(site.parent.parent/"Scripts/python.exe"),str(Path(probe.__file__).resolve()),"run-taskdialog",
        "--source-commit",SOURCE["commit"],"--source-tree",SOURCE["tree"],"--output",
        str(Path(temporary)/"costflow-taskdialog-capability"),"--confirm",probe.TASK_CONFIRM]
    target_argv = [str(base),"-I","-S","-B","-c",probe.BOOTSTRAP,str(site),str(Path(probe.__file__).resolve()),"taskdialog-fixture"]
    # Keep the real root contract, image hashing, source checker and CLI; inject OS facts.
    psutil.Process = lambda pid: SimpleNamespace(is_running=lambda:True,exe=lambda:str(base),
        ppid=lambda:os.getppid() if pid == os.getpid() else 1,create_time=lambda:2 if pid == os.getpid() else 1,
        cmdline=lambda:target_argv if pid == os.getpid() else parent_argv)
    probe.native.local_image_path = lambda value:Path(value)
    probe.sys = SimpleNamespace(platform="win32",_base_executable=str(base),stdin=sys.stdin)
    env = dict(os.environ,GITHUB_ACTIONS="true",GITHUB_SHA=SOURCE["commit"],GITHUB_RUN_ATTEMPT="1",RUNNER_TEMP=temporary)
    probe.os = SimpleNamespace(name="nt",environ=env,getpid=os.getpid,getppid=os.getppid)
    def git(arguments,**options):
        assert arguments[0] == "git" and 0 < options["timeout"] <= 12
        value = SOURCE["commit"]+"\n" if arguments[-1] == "HEAD" else SOURCE["tree"]+"\n" if arguments[-1] == "HEAD^{tree}" else ""
        options["stdout"].write(value.encode())
        return SimpleNamespace(returncode=0)
    probe.subprocess.run = git
    ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE
    state = SimpleNamespace(callback=None,closing=False,done=False,ui=threading.get_ident())
    def send(hwnd,message,wparam,lparam):
        if message == 0x466:
            assert (hwnd,wparam,lparam) == (HWND,2,0) and threading.get_ident() == state.ui
            if case == "missing-callback":
                state.done = True
                return 0
            actual = (HWND+1 if case == "wrong-callback-root" else HWND,2,1 if case == "external-ok" else 2,0,0)
            result = state.callback(*actual)
            if case == "duplicate-cancel":
                assert state.callback(HWND,2,2,0,0) == 1
            if case == "wrong-thread":
                results = []
                child = threading.Thread(target=lambda:results.append(state.callback(HWND,2,2,0,0)))
                child.start()
                child.join(1)
                assert results == [1] and not child.is_alive()
            state.closing, state.done = result == 0, result != 0
        return 0
    def dialog(config,button,_radio,_checked):
        assert not config._obj.dwCommonButtons and not config._obj.cButtons and not config._obj.hwndParent
        signature = ctypes.CFUNCTYPE(ctypes.c_int32,ctypes.c_void_p,ctypes.c_uint32,ctypes.c_size_t,ctypes.c_ssize_t,ctypes.c_ssize_t)
        state.callback = ctypes.cast(config._obj.pfCallback,signature)
        state.callback(HWND,7,0,0,0)  # SDK construction notification does not mean ready.
        state.callback(HWND,0,0,0,0)
        deadline = time.monotonic()+8
        while not state.done:
            assert time.monotonic() < deadline
            if state.closing:
                time.sleep(0.002)  # Close acknowledgement is not destruction.
                if case != "missing-destroy":
                    state.callback(HWND,5,0,0,0)
                state.done = True
            else:
                state.callback(HWND,4,0,0,0)
                time.sleep(0.001)
        ctypes.cast(button,ctypes.POINTER(ctypes.c_int32))[0] = 1 if case == "wrong-return-button" else 2
        return -2147467259 if case == "negative-hresult" else 0
    def version(pointer):
        ctypes.cast(pointer,ctypes.POINTER(ctypes.c_uint32))[1] = 6
        return 0
    user = SimpleNamespace(SendMessageW=Call(send),IsWindowVisible=Call(lambda _:True),
        CreateWindowExW=Call(lambda *_:SENTINEL),DestroyWindow=Call(lambda _:case != "cleanup-failed"),
        PeekMessageW=Call(lambda *_:0),TranslateMessage=Call(lambda *_:0),DispatchMessageW=Call(lambda *_:0))
    kernel = SimpleNamespace(CreateActCtxW=Call(lambda *_:123),ActivateActCtx=Call(lambda *_:1),
        DeactivateActCtx=Call(lambda *_:1),ReleaseActCtx=Call(lambda *_:None))
    common = SimpleNamespace(DllGetVersion=Call(version),TaskDialogIndirect=Call(dialog))
    ctypes.WinDLL = lambda name,**_: {"user32":user,"kernel32":kernel,"comctl32":common}[name]


@pytest.mark.parametrize("case",["normal","negative-hresult","missing-destroy","wrong-return-button","missing-callback",
    "external-ok","wrong-callback-root","duplicate-cancel","wrong-thread","cleanup-failed"])
def test_actual_fixture_cli_return_ipc_and_natural_exit(tmp_path,case):
    program = "\n".join(("import sys",f"sys.path[:0]={[str(probe.ROOT),str(probe.ROOT/'tests')]!r}",
        "from test_cloud_windows_taskdialog_close import install_fixture_native_facts,probe",
        f"install_fixture_native_facts({case!r},{str(tmp_path)!r})",
        "try: result=probe.main()",
        "except Exception as e:",
        " import json; print(json.dumps({'capability_entry':'failed','failure_code':e.code if isinstance(e,probe.Refusal) else 'operation-failed'}),flush=True);result=1",
        "raise SystemExit(result)"))
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        child = subprocess.Popen([sys.executable,"-I","-B","-c",program,"taskdialog-fixture"],
            stdin=subprocess.PIPE,stdout=output,stderr=errors)
        try:
            offset = 0
            def command(value):
                child.stdin.write((value+"\n").encode())
                child.stdin.flush()
            for phase,action in zip(probe.TASK_PHASES,(None,"marquee","queue-close"),strict=True):
                if action:
                    command(action)
                event,offset = probe.taskdialog_event(output,child,offset,phase,time.monotonic()+5)
                assert event["hwnd"] == HWND
            command("release-close")
            termination = probe.taskdialog_termination()
            if case not in {"normal","cleanup-failed"}:
                expected = "fixture-dialog-rejected" if case == "negative-hresult" else "fixture-destroy-rejected" if case == "missing-destroy" else "fixture-close-rejected" if case == "wrong-return-button" else "fixture-callback-rejected"
                with pytest.raises(probe.Refusal,match=expected):
                    probe.taskdialog_event(output,child,offset,"drained",time.monotonic()+5,termination=termination)
                assert not probe.taskdialog_termination_passed(termination)
                child.stdin.close()  # Failure teardown gives the owned receiver EOF, not another command.
            else:
                event,offset = probe.taskdialog_event(output,child,offset,"drained",time.monotonic()+5,termination=termination)
                assert termination == {"close_requested":True,"cancel_callback":True,"destroyed":True,"failed":False,"hresult":0,"button":"cancel"}
                assert event["hwnd"] == 0 and event["sentinel"] == SENTINEL
                command("finish")
                if case == "normal":
                    event,offset = probe.taskdialog_event(output,child,offset,"completed",time.monotonic()+5)
                    assert event["hwnd"] == event["sentinel"] == 0
            assert child.wait(timeout=3) == (0 if case == "normal" else 1)
        finally:
            if child.poll() is None:
                child.kill()  # Only this test's retained Linux Popen; never a PID lookup.
                child.wait(timeout=3)
            child.stdin.close()


def test_second_native_failure_bytes_and_boundary_are_retained():
    raw = (probe.ROOT/"tests/fixtures/cloud_windows_taskdialog_37724933481/safe-summary.json").read_bytes()
    assert len(raw) == 19664 and hashlib.sha256(raw).hexdigest() == "3c1f36c6c8009cd0c1b37c452999828eed0569a61b56eb5499b29efa4ab5f1a2"
    value = json.loads(raw)
    assert value["schema"] == "costflow.owned_taskdialog_compatibility.v2"
    assert value["status"] == "failed" and value["checkpoint"] == "drain" and value["failure_code"] == "ready-rejected"
    assert value["forced_cleanup"] and value["checks"]["cleanup_passed"]
    assert not value["checks"]["drained"] and not value["checks"]["natural_exit"]
    for phase in probe.TASK_PHASES:
        assert value["observations"][phase]["classified"] and len(value["observations"][phase]["dialog"]["nodes"]) == 10
    assert len(value["observations"]["close-queued"]["sentinel"]["nodes"]) == 1
    assert value["focused_idok_coverage"] == "observed" and "termination" not in value


@pytest.mark.parametrize("case",["before-created","after-created","wrong-hwnd","duplicate","late","wparam","lparam","wrong-thread"])
def test_constructed_notification_binds_only_the_same_ui_root_before_ready(case):
    from test_cloud_windows_taskdialog_capability import FixtureUser

    user, events = FixtureUser(), []
    state = probe.TaskDialogFixtureState(user,events.append,time.monotonic()+1)
    if case in {"after-created","wrong-hwnd","late"}:
        state.callback(HWND,0,0,0,0)
    if case == "late":
        state.callback(HWND,4,0,0,0)
    if case == "wrong-thread":
        child = threading.Thread(target=lambda:state.callback(HWND,7,0,0,0))
        child.start()
        child.join(1)
        assert not child.is_alive()
    else:
        state.callback(HWND+1 if case == "wrong-hwnd" else HWND,7,1 if case == "wparam" else 0,1 if case == "lparam" else 0,0)
        if case == "duplicate":
            state.callback(HWND,7,0,0,0)
    if case in {"before-created","after-created"}:
        assert not state.failed and state.constructed and state.hwnd == HWND and not state.ready
        assert events == [] and not state.consumed and not state.cancel_callback and not state.destroyed
        if case == "before-created":
            assert user.calls == []
            state.callback(HWND,0,0,0,0)
        state.callback(HWND,4,0,0,0)
        assert not state.failed and len(events) == 1 and events[0]["phase"] == "determinate"
    else:
        assert state.failed and not state.consumed and not state.cancel_callback


@pytest.mark.parametrize("case",["absent","not-requested","missing-cancel","missing-destroy","failed","negative-hresult","other-button",
    "boolean-hresult","signed-hresult","oversize-hresult","extra-sensitive-key","unknown-button","numeric-bool"])
def test_termination_projection_is_strict_and_cannot_create_success(case):
    value = synthetic_report()
    terminal = value["termination"]
    rejects = case in {"boolean-hresult","signed-hresult","oversize-hresult","extra-sensitive-key","unknown-button","numeric-bool"}
    if case == "absent":
        del value["termination"]
    elif case == "not-requested":
        terminal["close_requested"] = False
    elif case == "missing-cancel":
        terminal["cancel_callback"] = False
    elif case == "missing-destroy":
        terminal["destroyed"] = False
    elif case == "failed":
        terminal["failed"] = True
    elif case == "negative-hresult":
        terminal["hresult"] = 0x80004005
    elif case == "other-button":
        terminal["button"] = "other"
    elif case == "boolean-hresult":
        terminal["hresult"] = True
    elif case == "signed-hresult":
        terminal["hresult"] = -1
    elif case == "oversize-hresult":
        terminal["hresult"] = 2**32
    elif case == "extra-sensitive-key":
        terminal["raw_path"] = "PRIVATE SID /path"
    elif case == "unknown-button":
        terminal["button"] = "PRIVATE message"
    else:
        terminal["destroyed"] = 1
    if rejects:
        with pytest.raises(probe.Refusal,match="ready-rejected"):
            probe.taskdialog_safe_summary(value)
    else:
        result = probe.validate_taskdialog_summary(probe.taskdialog_safe_summary(value))
        assert result["status"] == "failed" and not result["product"] and not result["release"]


@pytest.mark.parametrize("case",["normal","exited","late","bad-terminal","bad-shape","first-refusal","unknown-exception"])
def test_drain_admission_preserves_bound_terminal_state_and_deadline(case):
    terminal = synthetic_report()["termination"]
    event = {"phase":"drained","hwnd":0,"sentinel":SENTINEL,"common_controls_v6":True,"termination":terminal}
    if case == "bad-terminal":
        terminal["destroyed"] = False
    elif case == "bad-shape":
        event["raw_body"] = "PRIVATE SID"
    elif case == "first-refusal":
        terminal["hresult"] = 0x80004005
        event = {"capability_entry":"failed","failure_code":"fixture-dialog-rejected","termination":terminal}
    elif case == "unknown-exception":
        event = {"capability_entry":"failed","failure_code":"operation-failed"}
    with tempfile.TemporaryFile() as output:
        output.write((json.dumps(event)+"\n").encode())
        output.flush()
        facts = probe.taskdialog_termination()
        child = SimpleNamespace(poll=lambda:1 if case == "exited" else None)
        if case == "normal":
            probe.taskdialog_event(output,child,0,"drained",time.monotonic()+1,termination=facts)
            assert facts == terminal
        else:
            code = {"late":"timed-out","first-refusal":"fixture-dialog-rejected","unknown-exception":"operation-failed"}.get(case,"ready-rejected")
            with pytest.raises(probe.Refusal,match=code):
                probe.taskdialog_event(output,child,0,"drained",0 if case == "late" else time.monotonic()+1,termination=facts)
            if case in {"first-refusal","bad-terminal"}:
                assert facts == terminal  # Measured fixed facts survive the refusal, never a pass.

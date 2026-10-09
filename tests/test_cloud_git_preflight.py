"""Synthetic local Git/process regressions; no real remote or Windows executable."""

import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import psutil
import pytest
import yaml

from scripts import cloud_dev


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "synthetic repo 空间"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args],
                                       stdin=subprocess.DEVNULL, timeout=5, text=True).strip()

    git("init", "-q")
    (root / ".gitattributes").write_text("*.txt text eol=crlf\n", encoding="utf-8")
    (root / "tracked.txt").write_bytes(b"synthetic\r\n")
    git("add", ".")
    git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
        "commit", "-qm", "Synthetic local source")
    return root, git, git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")


def test_real_source_crlf_spaces_and_unicode_remains_strict(repository, monkeypatch):
    root, _, commit, tree = repository
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_source(commit, tree)["clean"] is True
    (root / "tracked.txt").write_bytes(b"changed\r\n")
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


def test_real_untracked_temporary_file_cannot_be_ignored(repository, monkeypatch):
    root, _, commit, tree = repository
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    (root / "temporary.log").write_text("synthetic", encoding="utf-8")
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


@pytest.mark.parametrize("args", [("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"),
                                  ("status", "--porcelain", "--untracked-files=all"),
                                  ("status", "--porcelain", "--untracked-files=normal"),
                                  ("status", "--porcelain"), ("rev-parse", "--show-toplevel"),
                                  ("rev-parse", "HEAD:tests/fixtures/inputs.zip"),
                                  ("ls-tree", "-z", "HEAD", "--", "scripts/cloud_windows_payload_qa_binding.json"),
                                  ("hash-object", "--no-filters", "--", "scripts/cloud_windows_payload_qa_binding.json"),
                                  ("ls-files", "--cached", "--others", "--exclude-standard", "-z")])
def test_every_source_git_call_closes_stdin_and_times_out(repository, monkeypatch, args):
    root = repository[0]
    real_run = subprocess.run

    def stalled(command, **kwargs):
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 0.15
        assert stat.S_ISREG(os.fstat(kwargs["stdout"].fileno()).st_mode)
        assert stat.S_ISREG(os.fstat(kwargs["stderr"].fileno()).st_mode)
        return real_run([sys.executable, "-c", "import time; time.sleep(5)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", stalled)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_TIMEOUT", 0.15)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        cloud_dev.git_preflight(root, *args, phase="synthetic.timeout")
    assert time.monotonic() - started < 2


def _descendant_timeout_fixture(tmp_path, *, failure=None, child_seconds=2):
    child = tmp_path / "synthetic_child.py"
    child_marker = tmp_path / "child.json"
    child.write_text(
        "import json,os,time\nfrom pathlib import Path\n"
        f"s=os.fstat(1);Path({str(child_marker)!r}).write_text(json.dumps({{'pid':os.getpid(),"
        f"'ppid':os.getppid(),'stdout_device':s.st_dev,'stdout_inode':s.st_ino}}))\ntime.sleep({child_seconds!r})\n",
        encoding="utf-8")
    marker = tmp_path / "owned-child-pid"
    timed_out = tmp_path / "parent-timeout.json"
    reaped = tmp_path / "supervisor-reaped.json"
    cleanup = tmp_path / "supervisor-cleanup.json"
    request = tmp_path / "supervisor-cleanup-request"
    supervisor_source = tmp_path / "supervisor.py"
    config = dict(marker=str(marker), request=str(request), reaped=str(reaped), cleanup=str(cleanup), failure=failure)
    # This new supervisor is the probe parent and the descendant's direct owner
    # on every platform. Pytest and PID1 never adopt the fixture's children.
    supervisor_source.write_text("CONFIG=" + repr(config) + "\n" + textwrap.dedent('''\
        import json,os,signal,subprocess,sys,time
        from pathlib import Path
        marker=Path(CONFIG['marker']);request=Path(CONFIG['request']);reaped=Path(CONFIG['reaped'])
        deadline=time.monotonic()+5
        child=None;exit_code=0;closing=False
        receipt={'supervisor_pid':os.getpid(),'cleanup_complete':False,'cancel_requests':0,'errors':[],'reaped':[]}
        def error(exc):
            if len(receipt['errors'])<8:
                receipt['errors'].append({'type':type(exc).__name__,'errno':getattr(exc,'errno',None)})
        def interrupt(signum,frame):
            receipt['cancel_requests']+=1
        def collect(limit):
            while time.monotonic()<limit:
                if receipt['cancel_requests'] and not closing:raise KeyboardInterrupt
                if os.name=='posix':
                    waited,status=os.waitpid(child.pid,os.WNOHANG)
                    if waited:
                        code=os.waitstatus_to_exitcode(status);child.returncode=code
                        return {'pid':child.pid,'waited_pid':waited,'exit_code':code,'reap_method':'waitpid'}
                    time.sleep(.01)
                else:
                    try:
                        code=child.wait(timeout=min(.05,max(.01,limit-time.monotonic())))
                        return {'pid':child.pid,'exit_code':code,'reap_method':'Popen.wait'}
                    except subprocess.TimeoutExpired:pass
            raise subprocess.TimeoutExpired('owned wait',5)
        handled=(signal.SIGINT,signal.SIGTERM)
        if hasattr(signal,'SIGBREAK'):handled+=(signal.SIGBREAK,)
        try:
            for sig in handled:signal.signal(sig,interrupt)
            child=subprocess.Popen([sys.executable,'-B',sys.argv[1]],stdin=subprocess.DEVNULL)
            receipt['child_pid']=child.pid
            marker.write_text(str(child.pid))
            while not request.exists() and time.monotonic()<deadline-1:
                if receipt['cancel_requests']:raise KeyboardInterrupt
                time.sleep(.01)
            if receipt['cancel_requests']:raise KeyboardInterrupt
            if not request.exists():raise subprocess.TimeoutExpired('owned cleanup request',4)
            if CONFIG['failure']=='identity':raise PermissionError(13,'controlled identity read')
            if CONFIG['failure']=='receipt':
                (request.parent/'missing'/'receipt.json').write_text('{}')
            if CONFIG['failure']=='interrupt':signal.raise_signal(signal.SIGINT)
            if receipt['cancel_requests']:raise KeyboardInterrupt
            identity={'pid':child.pid,'ppid':os.getpid()}
            if sys.platform=='linux':
                raw=Path('/proc/'+str(child.pid)+'/stat').read_text();parts=raw[raw.rfind(')')+2:].split()
                identity.update(ppid=int(parts[1]),pgid=int(parts[2]),sid=int(parts[3]),starttime_ticks=int(parts[19]),
                                boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
                assert identity['ppid']==os.getpid()
            proof=collect(deadline-1)
            receipt['reaped'].append(proof)
            reaped.write_text(json.dumps({**proof,'supervisor_pid':os.getpid(),'descendant_identity_before_wait':identity}))
        except BaseException as exc:
            error(exc);exit_code=1
        finally:
            # Process-local signal handlers protect reaping from repeated interrupts.
            closing=True
            for sig in handled:signal.signal(sig,signal.SIG_IGN)
            if CONFIG['failure']=='interrupt':
                signal.raise_signal(signal.SIGINT);signal.raise_signal(signal.SIGINT)
            if child is None:
                receipt['cleanup_complete']=True
            else:
                try:
                    if child.returncode is None:
                        # This Popen owns a direct, unreaped child; no PID/name selection.
                        if os.name=='posix':os.kill(child.pid,signal.SIGKILL)
                        else:child.kill()
                        proof=collect(deadline)
                        receipt['reaped'].append(proof)
                    receipt['cleanup_complete']=child.returncode is not None
                except (OSError,subprocess.SubprocessError) as exc:
                    error(exc);exit_code=1
            if not receipt['cleanup_complete']:exit_code=1
            Path(CONFIG['cleanup']).write_text(json.dumps(receipt))
        sys.exit(exit_code)
        '''), encoding="utf-8")
    return child, marker, child_marker, timed_out, reaped, cleanup, request, supervisor_source


def _finish_descendant_supervisor(process, request, *, first_wait=5):
    """Ask the exact fixture owner to reap, including after an outer wait timeout."""
    deadline = time.monotonic() + 6
    events = []
    process._fixture_cleanup_events = events
    try:
        request.write_text("cleanup", encoding="ascii")
    except OSError as error:
        events.append({"operation": "request", "type": type(error).__name__, "errno": error.errno})
    try:
        return process.wait(timeout=min(first_wait, max(0.01, deadline - time.monotonic())))
    except subprocess.TimeoutExpired:
        events.append({"operation": "wait", "type": "TimeoutExpired", "errno": None})
        signum = signal.SIGTERM if os.name != "nt" else signal.CTRL_BREAK_EVENT
        try:
            process.send_signal(signum)
            events.append({"operation": "signal_owned_supervisor", "signal": int(signum), "errno": None})
        except OSError as error:
            events.append({"operation": "signal_owned_supervisor", "type": type(error).__name__, "errno": error.errno})
        # Its signal handler enters finally and reaps before the owner exits.
        return process.wait(timeout=max(0.01, deadline - time.monotonic()))


def test_descendant_inherited_output_does_not_extend_timeout(tmp_path, monkeypatch):
    child, marker, child_marker, timed_out, reaped, cleanup, request, supervisor_source = _descendant_timeout_fixture(tmp_path)
    supervisors = []
    output_identity = []

    def stalled(command, **kwargs):
        output = os.fstat(kwargs["stdout"].fileno())
        output_identity.append((output.st_dev, output.st_ino))
        supervisor = subprocess.Popen([sys.executable, "-B", str(supervisor_source), str(child)],
                                      stdin=subprocess.DEVNULL, stdout=kwargs["stdout"], stderr=kwargs["stderr"],
                                      creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        supervisors.append(supervisor)
        try:
            supervisor.wait(timeout=kwargs["timeout"])
        except subprocess.TimeoutExpired:
            timed_out.write_text(json.dumps({"pid": int(marker.read_text()), "parent_pid": supervisor.pid,
                                             "parent_timed_out": True}))
            raise
        raise AssertionError("probe parent did not time out")

    monkeypatch.setattr(cloud_dev.subprocess, "run", stalled)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_TIMEOUT", 0.3)
    started = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match="timed out"):
            cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.descendant")
        assert time.monotonic() - started < 1.5
        assert supervisors[0].poll() is None and psutil.pid_exists(int(marker.read_text()))
        assert json.loads(timed_out.read_text())["parent_timed_out"] is True
    finally:
        for supervisor in supervisors:
            assert _finish_descendant_supervisor(supervisor, request) == 0
    proof = json.loads(reaped.read_text())
    descendant = json.loads(child_marker.read_text())
    assert proof["pid"] == descendant["pid"] == int(marker.read_text())
    assert proof["exit_code"] == 0 and not psutil.pid_exists(proof["pid"])
    assert descendant["ppid"] == proof["supervisor_pid"] == supervisors[0].pid
    if os.name == "posix":
        assert proof["reap_method"] == "waitpid" and proof["waited_pid"] == proof["pid"]
    else:
        assert proof["reap_method"] == "Popen.wait" and "waited_pid" not in proof
    if sys.platform == "linux":
        assert proof["descendant_identity_before_wait"]["ppid"] == proof["supervisor_pid"]
    assert (descendant["stdout_device"], descendant["stdout_inode"]) == output_identity[0]
    assert json.loads(cleanup.read_text())["cleanup_complete"] is True


@pytest.mark.parametrize("failure", ["identity", "receipt", "interrupt", "group_interrupt", "outer_timeout"])
def test_descendant_supervisor_exception_reaps_only_its_owned_children(tmp_path, failure):
    fault = failure if failure in ("identity", "receipt", "interrupt") else None
    child, marker, child_marker, timed_out, reaped, cleanup, request, supervisor_source = _descendant_timeout_fixture(
        tmp_path, failure=fault, child_seconds=60)
    started = time.monotonic()
    process = subprocess.Popen([sys.executable, "-B", str(supervisor_source), str(child)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=os.name != "nt",
                               creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            process.wait(timeout=0.3)
        descendant = json.loads(child_marker.read_text())
        assert descendant["pid"] == int(marker.read_text()) and descendant["ppid"] == process.pid
        if failure == "group_interrupt":
            if os.name == "posix":
                assert process.poll() is None and os.getpgid(process.pid) == process.pid
                os.killpg(process.pid, signal.SIGINT)
            else:
                process.send_signal(signal.CTRL_BREAK_EVENT)
    finally:
        code = _finish_descendant_supervisor(process, request, first_wait=0.01 if failure == "outer_timeout" else 5)
    assert code == 1 and time.monotonic() - started < 6
    receipt = json.loads(cleanup.read_text())
    descendant = json.loads(child_marker.read_text())
    assert receipt["supervisor_pid"] == process.pid and receipt["cleanup_complete"] is True
    assert receipt["child_pid"] == descendant["pid"] == int(marker.read_text())
    assert [row["pid"] for row in receipt["reaped"]] == [descendant["pid"]]
    assert not psutil.pid_exists(descendant["pid"])
    for proof in receipt["reaped"]:
        if os.name == "posix":
            assert proof["reap_method"] == "waitpid" and proof["waited_pid"] == proof["pid"]
        else:
            assert proof["reap_method"] == "Popen.wait" and "waited_pid" not in proof
    expected = {"identity": ("PermissionError", 13), "receipt": ("FileNotFoundError", 2),
                "interrupt": ("KeyboardInterrupt", None), "group_interrupt": ("KeyboardInterrupt", None),
                "outer_timeout": ("KeyboardInterrupt", None)}[failure]
    assert (receipt["errors"][0]["type"], receipt["errors"][0]["errno"]) == expected
    assert not reaped.exists()
    if failure == "outer_timeout":
        assert [row["operation"] for row in process._fixture_cleanup_events] == ["wait", "signal_owned_supervisor"]


def test_crlf_output_and_windows_argument_are_not_rewritten(tmp_path, monkeypatch, capsys):
    windows_path = Path(r"C:\synthetic path\源代码")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    real_run = subprocess.run

    def echo(command, **kwargs):
        assert command[-3:] == [str(windows_path), "rev-parse", "HEAD"]
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        assert kwargs["env"]["GCM_INTERACTIVE"] == "never"
        assert "credential.helper=" in command and "core.fsmonitor=false" in command
        return real_run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'local\\r\\n')"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", echo)
    assert cloud_dev.git_preflight(windows_path, "rev-parse", "HEAD", phase="synthetic.crlf") == "local\r\n"
    captured = capsys.readouterr()
    assert captured.out == "" and str(windows_path) not in captured.err
    assert all(set(json.loads(line)) == {"git_preflight", "state"} for line in captured.err.splitlines())


def test_git_errors_do_not_expose_child_output(tmp_path, monkeypatch, capsys):
    real_run = subprocess.run

    def failure(command, **kwargs):
        return real_run([sys.executable, "-c",
                         "import sys; print('synthetic-private', file=sys.stderr); sys.exit(1)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", failure)
    with pytest.raises(RuntimeError, match="preflight failed") as error:
        cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.error")
    assert "synthetic-private" not in str(error.value) + capsys.readouterr().err


def _assert_promisor_contract(repository, tmp_path, monkeypatch):
    root, git, commit, tree = repository
    marker = tmp_path / "synthetic-remote-called"
    helper = tmp_path / "git-remote-synthetic"
    helper.write_text("#!/bin/sh\nprintf invoked > '" + str(marker) + "'\nexit 1\n", encoding="utf-8")
    helper.chmod(0o700)
    git("config", "remote.origin.url", "synthetic::unused")
    git("config", "remote.origin.promisor", "true")
    git("config", "extensions.partialClone", "origin")
    # Remove only the known loose object created by this synthetic fixture.
    (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
           "GIT_ALLOW_PROTOCOL": "synthetic", "GIT_TERMINAL_PROMPT": "0"}
    env.pop("GIT_NO_LAZY_FETCH", None)
    native = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    assert native.returncode != 0 and marker.exists()  # Local fake helper, no network.
    marker.unlink()
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    monkeypatch.setenv("PATH", env["PATH"])
    with pytest.raises(RuntimeError, match="preflight failed: source.tree"):
        cloud_dev.check_source(commit, tree)
    assert not marker.exists()


def _owned_promisor_contract(repository, tmp_path, *, fault=None):
    """Linux-only owner for this exact synthetic Git error-helper contract."""
    root, _, commit, tree = repository
    started = time.monotonic()
    receipt_path = tmp_path / "promisor-owner.json"
    supervisor = tmp_path / "promisor-owner.py"
    config = dict(root=str(root), tmp=str(tmp_path), commit=commit, tree=tree, receipt=str(receipt_path),
                  module=str(Path(__file__).resolve()), repo=str(cloud_dev.ROOT),
                  deadline=started + 5, fault=fault)
    supervisor.write_text("CONFIG=" + repr(config) + "\n" + textwrap.dedent('''\
        import ctypes,json,os,runpy,signal,subprocess,sys,time
        from pathlib import Path
        import pytest
        sys.path.insert(0,CONFIG['repo'])
        from scripts import phase7s_pytest_lanes as lanes
        from scripts.pytest_file_checkpoint_plugin import write_progress
        receipt={'contract_passed':False,'cleanup_complete':False,'spawned':[],'direct_waits':[],
                 'reaped':[],'errors':[],'cancel_requests':0,'dropped':0}
        spawn=lanes._lane_process_identity(os.getpid())
        receipt['supervisor_identity']=spawn
        def error(exc):
            if len(receipt['errors'])<8:
                receipt['errors'].append({'type':type(exc).__name__,'errno':getattr(exc,'errno',None)})
        def interrupt(signum,frame):
            receipt['cancel_requests']+=1
            raise KeyboardInterrupt
        def expired(signum,frame):
            raise subprocess.TimeoutExpired('synthetic promisor contract',5)
        OriginalPopen=subprocess.Popen
        class ObservedPopen(OriginalPopen):
            def __init__(self,*args,**kwargs):
                operation=next((x for x in args[0] if x in ('config','rev-parse')),'other')
                if CONFIG['fault']=='timeout' and args[0]==['git','-C',CONFIG['root'],'rev-parse','HEAD^{tree}']:
                    helper=Path(CONFIG['tmp'])/'git-remote-synthetic'
                    original=helper.read_text();assert original.endswith('exit 1\\n')
                    helper.write_text(original[:-7]+'sleep 60\\n')
                    receipt['controlled_timeout_helper']=True
                super().__init__(*args,**kwargs)
                self._owned_identity=lanes._lane_process_identity(self.pid)
                self._owned_wait_recorded=False
                if len(receipt['spawned'])<16:
                    receipt['spawned'].append({'caller_pid':os.getpid(),'operation':operation,'identity':self._owned_identity})
                else:receipt['dropped']+=1
            def wait(self,*args,**kwargs):
                code=super().wait(*args,**kwargs)
                if not getattr(self,'_owned_wait_recorded',False):
                    self._owned_wait_recorded=True
                    if len(receipt['direct_waits'])<16:
                        receipt['direct_waits'].append({'pid':self.pid,'exit_code':code,'method':'Popen.wait'})
                    else:receipt['dropped']+=1
                return code
        code=1
        try:
            for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,interrupt)
            signal.signal(signal.SIGALRM,expired)
            libc=ctypes.CDLL(None,use_errno=True)
            if libc.prctl(36,1,0,0,0)!=0:raise OSError(ctypes.get_errno(),'subreaper refused')
            signal.setitimer(signal.ITIMER_REAL,max(.001,CONFIG['deadline']-time.monotonic()))
            subprocess.Popen=ObservedPopen
            namespace=runpy.run_path(CONFIG['module'])
            root=Path(CONFIG['root'])
            def git(*args):
                return subprocess.check_output(['git','-C',str(root),*args],stdin=subprocess.DEVNULL,
                                               timeout=5,text=True).strip()
            with pytest.MonkeyPatch.context() as patch:
                namespace['_assert_promisor_contract']((root,git,CONFIG['commit'],CONFIG['tree']),Path(CONFIG['tmp']),patch)
            receipt['contract_passed']=True
            if CONFIG['fault']=='assertion':raise AssertionError('controlled contract tail')
            if CONFIG['fault']=='interrupt':signal.raise_signal(signal.SIGINT)
            code=0
        except BaseException as exc:error(exc)
        finally:
            for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGALRM):signal.signal(sig,signal.SIG_IGN)
            signal.setitimer(signal.ITIMER_REAL,0)
            limit=CONFIG['deadline']+1
            known={}
            while time.monotonic()<limit:
                observed=lanes._lane_group_observation(spawn)
                receipt['last_group_observation']=observed
                known.update({m['pid']:m for m in observed['members'] if m['pid']!=os.getpid()})
                for member in observed['members']:
                    if member.get('ppid')!=os.getpid():continue
                    pid=member['pid'];known[pid]=member
                    try:
                        waited,status=os.waitpid(pid,os.WNOHANG)
                        if waited:
                            if len(receipt['reaped'])<16:
                                receipt['reaped'].append({'waited_pid':waited,'exit_code':os.waitstatus_to_exitcode(status),
                                                         'identity':member,'owner_pid':os.getpid()})
                            else:receipt['dropped']+=1
                        else:
                            # Kernel wait ownership holds this PID until real collection.
                            os.kill(pid,signal.SIGKILL)
                    except ChildProcessError:pass
                    except OSError as exc:error(exc)
                try:
                    waited,status=os.waitpid(-1,os.WNOHANG)
                except ChildProcessError:
                    receipt['cleanup_complete']=True;break
                if waited:
                    if len(receipt['reaped'])<16:
                        receipt['reaped'].append({'waited_pid':waited,'exit_code':os.waitstatus_to_exitcode(status),
                                                 'identity':known.get(waited),'owner_pid':os.getpid()})
                    else:receipt['dropped']+=1
                else:time.sleep(.005)
            if not receipt['cleanup_complete']:code=1
            write_progress(Path(CONFIG['receipt']),receipt)
        sys.exit(code)
        '''), encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-B", str(supervisor)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        code = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.send_signal(signal.SIGTERM)
        code = process.wait(timeout=max(.01, started + 6 - time.monotonic()))
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=max(.01, started + 6 - time.monotonic()))
    assert time.monotonic() - started < 6
    from scripts.pytest_file_checkpoint_plugin import PROGRESS_LIMIT
    with receipt_path.open("rb") as stream:
        raw = stream.read(PROGRESS_LIMIT + 1)
    assert len(raw) <= PROGRESS_LIMIT
    receipt = json.loads(raw)
    assert receipt["supervisor_identity"]["pid"] == process.pid
    assert receipt["cleanup_complete"] and receipt["dropped"] == 0
    owner = receipt["supervisor_identity"]
    for row in receipt["spawned"]:
        child = row["identity"]
        assert child["ppid"] == row["caller_pid"] == owner["pid"]
        assert child["pgid"] == child["sid"] == owner["pid"]
        assert child["boot_id"] == owner["boot_id"] and child["starttime_ticks"] >= owner["starttime_ticks"]
    assert {row["pid"] for row in receipt["direct_waits"]} == {row["identity"]["pid"] for row in receipt["spawned"]}
    for proof in receipt["reaped"]:
        assert proof["owner_pid"] == process.pid
        if proof["identity"] is not None:
            assert proof["identity"]["pid"] == proof["waited_pid"]
            assert proof["identity"]["pgid"] == proof["identity"]["sid"] == owner["pid"]
            assert proof["identity"]["boot_id"] == owner["boot_id"]
            assert proof["identity"]["starttime_ticks"] >= owner["starttime_ticks"]
        assert not psutil.pid_exists(proof["waited_pid"])
    return code, receipt


@pytest.mark.skipif(os.name == "nt", reason="Synthetic shell remote-helper witness runs on Linux")
def test_missing_promisor_tree_can_fetch_but_preflight_forbids_it(repository, tmp_path, monkeypatch):
    if sys.platform != "linux":
        _assert_promisor_contract(repository, tmp_path, monkeypatch)
        return
    code, receipt = _owned_promisor_contract(repository, tmp_path)
    assert code == 0 and receipt["contract_passed"] and receipt["errors"] == []


@pytest.mark.parametrize("fault", ["assertion", "interrupt", "timeout"])
@pytest.mark.skipif(sys.platform != "linux", reason="Test-owned Linux subreaper regression")
def test_promisor_owned_supervisor_keeps_failure_and_reaps_real_git_helpers(repository, tmp_path, monkeypatch, fault):
    code, receipt = _owned_promisor_contract(repository, tmp_path, fault=fault)
    assert code == 1 and receipt["cleanup_complete"]
    assert receipt["contract_passed"] is (fault != "timeout")
    if fault == "timeout":
        assert receipt["controlled_timeout_helper"] is True
    assert receipt["errors"][0]["type"] == {"assertion": "AssertionError", "interrupt": "KeyboardInterrupt",
                                            "timeout": "TimeoutExpired"}[fault]



def test_preflight_output_cap_fails_closed(tmp_path, monkeypatch):
    real_run = subprocess.run

    def output(command, **kwargs):
        return real_run([sys.executable, "-c", "print('x' * 32)"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", output)
    monkeypatch.setattr(cloud_dev, "GIT_PREFLIGHT_OUTPUT_LIMIT", 16)
    with pytest.raises(RuntimeError, match="output exceeds cap"):
        cloud_dev.git_preflight(tmp_path, "status", phase="synthetic.cap")


def test_nul_filename_output_is_preserved_exactly(tmp_path, monkeypatch):
    real_run = subprocess.run

    def output(command, **kwargs):
        return real_run([sys.executable, "-c",
                         "import sys; sys.stdout.buffer.write(b' spaced name\\n.txt\\x00')"], **kwargs)

    monkeypatch.setattr(cloud_dev.subprocess, "run", output)
    assert cloud_dev.git_preflight(tmp_path, "ls-files", "-z", phase="synthetic.names") == " spaced name\n.txt\0"


def test_source_status_whitespace_is_not_accepted_as_clean(monkeypatch):
    commit, tree = "a" * 40, "b" * 40

    def output(repository, *args, **kwargs):
        if args[0] == "ls-tree":
            return ""  # This metadata-only fixture has no protected material entries.
        return " \r\n" if args[0] == "status" else (commit if args[-1] == "HEAD" else tree) + "\r\n"

    monkeypatch.setattr(cloud_dev, "git_preflight", output)
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(commit, tree)


MATERIAL = "scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml"
ATTRIBUTES = (cloud_dev.ROOT / ".gitattributes").read_bytes()
BYTE_FORMS = [b"synthetic\nLF\n", "合成 UTF8\n".encode(),
              b"\xef\xbb\xbfsynthetic BOM\n", b"original\r\nCRLF\r\n",
              b"original mixed\r\nLF\n"]


def material_git(root, *args, override=False):
    """Real local Git, scoped config only; no network, credential or HOME edits."""
    env = {**os.environ, "GIT_CONFIG_COUNT": "0", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "1"}
    if override:
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.autocrlf", GIT_CONFIG_VALUE_0="false")
    return subprocess.check_output(["git", "-C", str(root), *args], env=env,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=5)


def material_checkout(tmp_path, raw, *, protected, override=False):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    source.mkdir()
    material_git(source, "init", "-q")
    material_git(source, "config", "core.autocrlf", "false")
    path = source / MATERIAL
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    if protected:
        (source / ".gitattributes").write_bytes(ATTRIBUTES)
    material_git(source, "add", ".")
    material_git(source, "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                 "commit", "-qm", "Synthetic fixed material")
    material_git(tmp_path, "clone", "-q", "--no-checkout", "--no-hardlinks", str(source), str(checkout))
    material_git(checkout, "config", "core.autocrlf", "true")
    material_git(checkout, "checkout", "-q", "HEAD", override=override)
    assert material_git(checkout, "show", "HEAD:" + MATERIAL) == raw
    return checkout


def test_real_shipping_lf_checkout_can_be_clean_with_different_bytes(tmp_path, monkeypatch):
    raw = (cloud_dev.ROOT / MATERIAL).read_bytes()
    assert len(raw) == 8954 and raw.count(b"\n") == 133 and b"\r" not in raw
    assert hashlib.sha256(raw).hexdigest() == "62812d141decf472030fc88c87a3e45491263cc0a9fc8346f84758c0c3135bff"
    root = material_checkout(tmp_path, raw, protected=False)
    actual = (root / MATERIAL).read_bytes()
    assert actual == raw.replace(b"\n", b"\r\n") and len(actual) == 9087
    assert hashlib.sha256(actual).hexdigest() == "da4e82ae31be1fd97109f3d965849f88f6528c03416fb55229fcfdd43abc9f0f"
    assert material_git(root, "status", "--porcelain") == b""
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")  # Keep this real witness at autocrlf=true on CI too.
    commit = material_git(root, "rev-parse", "HEAD").decode().strip()
    tree = material_git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    with pytest.raises(cloud_dev.SourceBindingError) as error:
        cloud_dev.check_source(commit, tree)
    assert error.value.code == "SOURCE_WORKTREE_BYTES_DIFFER"


@pytest.mark.parametrize("raw", BYTE_FORMS)
@pytest.mark.parametrize(("protected", "override"), [(True, False), (False, True)])
def test_real_checkout_preserves_lf_utf8_bom_crlf_and_mixed_bytes(tmp_path, monkeypatch, raw, protected, override):
    root = material_checkout(tmp_path, raw, protected=protected, override=override)
    assert (root / MATERIAL).read_bytes() == raw
    assert hashlib.sha256((root / MATERIAL).read_bytes()).digest() == hashlib.sha256(raw).digest()
    assert material_git(root, "status", "--porcelain") == b""
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_material_bytes() == 1


@pytest.mark.parametrize("change", ["bytes", "missing"])
def test_real_protected_material_drift_is_rejected(tmp_path, monkeypatch, change):
    root = material_checkout(tmp_path, b"synthetic fixed\n", protected=True)
    path = root / MATERIAL
    if change == "bytes":
        path.write_bytes(b"synthetic wrong SHA\n")
        assert hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(b"synthetic fixed\n").digest()
    elif change == "missing":
        path.unlink()  # Only the named synthetic fixture file.
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    with pytest.raises(cloud_dev.SourceBindingError) as error:
        cloud_dev.check_material_bytes()
    assert error.value.code == ("SOURCE_WORKTREE_BYTES_DIFFER" if change == "bytes" else "SOURCE_MATERIAL_LAYOUT_REJECTED")


def test_material_guard_ignores_untracked_private_file_and_logs_no_contents(tmp_path, monkeypatch, capsys):
    root = material_checkout(tmp_path, b"synthetic fixed\n", protected=True)
    (root / "synthetic-private.env").write_bytes(b"SYNTHETIC_PRIVATE_FILE_CONTENT")
    monkeypatch.setattr(cloud_dev, "ROOT", root)
    assert cloud_dev.check_material_bytes() == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "SYNTHETIC_PRIVATE" not in captured.err and "synthetic-private.env" not in captured.err


def test_material_attributes_and_windows_checkout_contract(tmp_path):
    root = material_checkout(tmp_path, b"synthetic fixed\n", protected=True)
    attrs = material_git(root, "check-attr", "text", "--", *cloud_dev.SOURCE_BYTE_MATERIALS).decode().splitlines()
    assert len(attrs) == 10 and all(row.endswith(": text: unset") for row in attrs)
    retained = ["deployment/server-reference/vendor/supabase/docker/docker-compose.yml",
                "business_api/sql/001_example.sql", "scripts/CostFlowCurrentUserRoot.cs"]
    attrs = material_git(root, "check-attr", "text", "eol", "--", *retained).decode().splitlines()
    assert all(row.endswith(": text: set") or row.endswith(": eol: lf") for row in attrs)
    workflow = yaml.safe_load((cloud_dev.ROOT / ".github/workflows/ci.yml").read_bytes())
    job = workflow["jobs"]["windows-checks"]
    assert {key: job["env"][key] for key in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")} == {
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "false"}
    steps = job["steps"]
    checkout = next(i for i, row in enumerate(steps) if row.get("uses", "").startswith("actions/checkout@"))
    verify = next(i for i, row in enumerate(steps) if "verify-material-bytes" in row.get("run", ""))
    setup = next(i for i, row in enumerate(steps) if row.get("name") == "Install dependencies and browser")
    assert checkout < verify < setup
    assert steps[verify]["id"] == "material_bytes" and steps[verify]["timeout-minutes"] == 1
    for name in ("Retained lane A", "Retained lane B with module isolation", "C desktop and client PostgreSQL partition"):
        condition = next(row["if"] for row in steps if row.get("name") == name)
        assert "steps.material_bytes.outcome == 'success'" in condition and "success()" in condition
        assert "!cancelled()" not in condition

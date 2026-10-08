"""Synthetic negative security/identity cases; no native Windows execution."""

import copy
import ctypes
import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_historical_diagnostic as d

SOURCE = {"commit": "1" * 40, "tree": "2" * 40}


class Function:
    def __init__(self, callback):
        self.callback = callback

    def __call__(self, *args):
        return self.callback(*args)


def snapshot(tmp_path, *, name="smartscreen.exe", session=2, visible=False, hwnd=False):
    s = {
        "session_id": 2,
        "desktop": "WinSta0/Default",
        "active": True,
        "windows": {},
        "processes": {},
        "security": {role: [] for role in d.SECURITY_PROCESSES},
    }
    if name:
        s["processes"]["10"] = {
            "pid": 10,
            "created": 100.0,
            "path": str(tmp_path / name),
            "sha256": "a" * 64,
            "session_id": session,
        }
        if name in s["security"]:
            s["security"][name] = [10]
    if hwnd:
        s["windows"]["20"] = {
            "hwnd": 20,
            "tid": 30,
            "pid": 10,
            "visible": visible,
            "owner_hwnd": 0,
            "class_sha256": "b" * 64,
        }
    return s


def payload(s):
    return {
        "schema": d.WINDOW_OBSERVATION_SCHEMA,
        "source": dict(SOURCE),
        "snapshots": [copy.deepcopy(s), copy.deepcopy(s)],
    }


@pytest.mark.parametrize("name", sorted(d.SECURITY_PROCESSES))
@pytest.mark.parametrize("session", [0, 2, 3])
def test_stable_background_security_identity_is_telemetry_only(tmp_path, name, session):
    s = d.validate_window_observation(
        payload(snapshot(tmp_path, name=name, session=session)), SOURCE
    )
    checks = {}
    d.guard_window_scope(s, s, "silent-install", {}, tmp_path / "CostFlow.exe", "c" * 64, checks)
    assert checks["guard.security"]["conditions"]["security_count"] == 1
    assert checks["guard.security"]["conditions"]["visible"] is False


@pytest.mark.parametrize("baseline", [False, True])
@pytest.mark.parametrize(
    "name,code",
    [
        ("smartscreen.exe", "guard.security"),
        ("consent.exe", "guard.security"),
        ("explorer.exe", "guard.new_owner"),
        ("ShellExperienceHost.exe", "guard.new_owner"),
        ("unknown.exe", "guard.new_owner"),
    ],
)
def test_visible_security_or_shell_hosted_prompt_and_unknown_windows_block(
    tmp_path, baseline, name, code
):
    s = snapshot(tmp_path, name=name, hwnd=True, visible=True)
    before = copy.deepcopy(s) if baseline else snapshot(tmp_path, name=None)
    # No caption/class heuristic is used to declare shell-owned UI benign.
    with pytest.raises(d.InfrastructureFailure) as caught:
        d.guard_window_scope(
            s, before, "silent-install", {}, tmp_path / "CostFlow.exe", "c" * 64, {}
        )
    assert caught.value.receipt["infrastructure_code"] == code


@pytest.mark.parametrize(
    "change",
    [
        "pid",
        "created",
        "path",
        "sha256",
        "session_id",
        "tid",
        "class_sha256",
        "owner_hwnd",
        "visible",
        "disappeared",
    ],
)
def test_baseline_process_and_hwnd_reuse_never_inherits_permission(tmp_path, change):
    before = snapshot(tmp_path, name="explorer.exe", hwnd=True)
    now = copy.deepcopy(before)
    if change == "disappeared":
        now["windows"] = {}
    elif change in now["processes"]["10"]:
        p = now["processes"]["10"]
        p[change] = p[change] + 1 if isinstance(p[change], (int, float)) else p[change] + "x"
    else:
        w = now["windows"]["20"]
        w[change] = (
            not w[change]
            if change == "visible"
            else w[change] + 1
            if isinstance(w[change], int)
            else "c" * 64
        )
    with pytest.raises(d.InfrastructureFailure) as caught:
        d.guard_window_scope(
            now, before, "login-visibility", {}, tmp_path / "CostFlow.exe", "c" * 64, {}
        )
    assert caught.value.receipt["infrastructure_code"] == "guard.baseline"


@pytest.mark.parametrize("scope", [None, "", "interactive-flow", "silENT-install"])
def test_phase_must_be_explicit_and_interactive_flow_is_unsupported(tmp_path, scope):
    s = snapshot(tmp_path, name=None)
    with pytest.raises(d.InfrastructureFailure, match="guard.scope"):
        d.guard_window_scope(s, s, scope, {}, tmp_path / "CostFlow.exe", "a" * 64, {})


@pytest.mark.parametrize(
    "scope,name,sha,code",
    [
        ("silent-install", "Setup.exe", "a" * 64, "guard.setup_window"),
        ("silent-install", "CostFlow.exe", "a" * 64, "guard.setup_window"),
        ("login-visibility", "Setup.exe", "a" * 64, "guard.image_only"),
        ("login-visibility", "Update.exe", "a" * 64, "guard.image_only"),
        ("login-visibility", "CostFlow.exe", "b" * 64, "guard.image_only"),
        ("login-visibility", "CostFlow.exe", "a" * 64, None),
    ],
)
def test_normal_installer_ui_is_outside_silent_scope_and_login_owner_is_exact(
    tmp_path, scope, name, sha, code
):
    s = snapshot(tmp_path, name=name, visible=True, hwnd=True)
    s["processes"]["10"]["sha256"] = sha
    s["passive"] = {"windows": {"20": {"uia": {"root_only": True, "property_errors": {},
        "pid": 10, "native_hwnd": 20, "is_dialog": False, "window_pattern": True, "is_modal": False}}}}

    def action():
        d.guard_window_scope(
            s,
            snapshot(tmp_path, name=None),
            scope,
            {10: (100.0, tmp_path / name)},
            tmp_path / "CostFlow.exe",
            "a" * 64,
            {},
        )

    if code:
        with pytest.raises(d.InfrastructureFailure, match=code):
            action()
    else:
        action()  # Window kind/login proof is separately required by the real driver.


@pytest.mark.parametrize(
    "mutation",
    [
        "missing",
        "extra",
        "source",
        "snapshots",
        "active",
        "desktop",
        "session",
        "missing-process",
        "path",
        "birth",
        "sha",
        "pid-bool",
        "missing-security",
        "duplicate-security",
        "role-path",
        "window-session",
        "hidden-unknown-field",
        "snapshot-change",
        "hwnd-reuse",
    ],
)
def test_partial_unreadable_and_raced_observations_fail_closed(tmp_path, mutation):
    s = snapshot(tmp_path, hwnd=True)
    value = payload(s)
    if mutation == "missing":
        del value["snapshots"]
    elif mutation == "extra":
        value["unknown"] = "SECRET"
    elif mutation == "source":
        value["source"]["commit"] = "3" * 40
    elif mutation == "snapshots":
        value["snapshots"].pop()
    elif mutation == "snapshot-change":
        value["snapshots"][1]["processes"]["10"]["created"] += 1
    elif mutation == "hwnd-reuse":
        value["snapshots"][1]["windows"]["20"]["tid"] += 1
    else:
        for s in value["snapshots"]:
            p, w = s["processes"]["10"], s["windows"]["20"]
            if mutation == "active":
                s["active"] = False
            elif mutation == "desktop":
                s["desktop"] = "WinSta0/Winlogon"
            elif mutation == "session":
                s["session_id"] = 0
            elif mutation == "missing-process":
                s["processes"] = {}
            elif mutation == "path":
                p["path"] = "relative.exe"
            elif mutation == "birth":
                p["created"] = float("nan")
            elif mutation == "sha":
                p["sha256"] = ""
            elif mutation == "pid-bool":
                p["pid"] = True
            elif mutation == "missing-security":
                del s["security"]["logonui.exe"]
            elif mutation == "duplicate-security":
                s["security"]["smartscreen.exe"] = [10, 10]
            elif mutation == "role-path":
                p["path"] = str(tmp_path / "fake.exe")
            elif mutation == "window-session":
                p["session_id"] = 3
            elif mutation == "hidden-unknown-field":
                w["visible"] = False
                w["unknown"] = 1
    with pytest.raises(RuntimeError):
        d.validate_window_observation(value, SOURCE)


@pytest.mark.parametrize(
    "state,size,ok,has_buffer,expected",
    [
        (0, 4, True, True, True),
        (4, 4, True, True, False),
        (0, 8, True, True, None),
        (0, 4, False, True, None),
        (0, 4, True, False, None),
    ],
)
def test_local_wts_typed_state_owned_buffer_and_no_remote_access(
    monkeypatch, state, size, ok, has_buffer, expected
):
    storage, freed = ctypes.c_int(state), []

    def query(server, session, kind, buffer, size_out):
        assert server is None and session == 2 and kind == 8
        buffer._obj.value = ctypes.addressof(storage) if has_buffer else None
        size_out._obj.value = size
        return ok

    api = SimpleNamespace(
        WTSQuerySessionInformationW=Function(query),
        WTSFreeMemory=Function(lambda p: freed.append(p.value)),
    )
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *_, **__: api, raising=False)
    if expected is None:
        with pytest.raises(d.ObserverPrimitiveFailure) as caught:
            d.local_session_active(2)
        assert caught.value.code == ("snapshot.session.query" if not ok else "snapshot.session.buffer" if not has_buffer else "snapshot.session.size")
    else:
        assert d.local_session_active(2) is expected
    assert bool(freed) == has_buffer


@pytest.mark.parametrize("mutation", [None, "birth", "path", "session", "denied", "budget"])
def test_real_synthetic_file_hash_and_fresh_process_identity(tmp_path, monkeypatch, mutation):
    import psutil

    image = tmp_path / "fake.exe"
    image.write_bytes(b"synthetic-image")
    reads = []

    def process(pid):
        reads.append(pid)
        if mutation == "denied":
            raise psutil.AccessDenied(pid)
        return SimpleNamespace(
            create_time=lambda: 101.0 if mutation == "birth" and len(reads) > 1 else 100.0,
            exe=lambda: (
                str(tmp_path / "reused.exe")
                if mutation == "path" and len(reads) > 1
                else str(image)
            ),
        )

    monkeypatch.setattr(psutil, "Process", process)
    monkeypatch.setattr(
        d, "local_process_session", lambda _: 3 if mutation == "session" and len(reads) > 1 else 2
    )
    monkeypatch.setattr(d.time, "monotonic", lambda: 100 if mutation == "budget" else 0)
    if mutation:
        with pytest.raises((RuntimeError, OSError, psutil.Error)):
            d.observed_process(10, 10)
    else:
        p = d.observed_process(10, 10)
        assert p["sha256"] == hashlib.sha256(image.read_bytes()).hexdigest() and reads == [10, 10]


@pytest.mark.parametrize("mode", ["timeout", "output-limit", "exit", "json", "valid"])
def test_observation_child_has_hard_timeout_no_pipes_and_fail_closed_output(
    tmp_path, monkeypatch, mode
):
    s = snapshot(tmp_path, name=None)

    command = (
        "/synthetic/base-python",
        "-I",
        "-S",
        "-B",
        "-c",
        d.OBSERVER_BOOTSTRAP,
        "/synthetic/venv-site",
        str(d.Path(d.__file__).resolve()),
        "--observe-windows",
        "--source-commit",
        SOURCE["commit"],
        "--source-tree",
        SOURCE["tree"],
    )
    monkeypatch.setattr(d, "observation_command", lambda _: command)

    def child(args, metadata, outgoing, errors):
        assert (
            "--observe-windows" in args
            and args[1:4] == ("-I", "-S", "-B")
            and metadata["timeout_seconds"] == 15
        )
        assert outgoing != subprocess.PIPE and errors != subprocess.PIPE
        metadata.update(direct_worker=True, worker_reaped=True, worker_terminated=False)
        if mode == "timeout":
            raise subprocess.TimeoutExpired(args, 15)
        outgoing.write(
            b"x" * 262145
            if mode == "output-limit"
            else b"{"
            if mode == "json"
            else json.dumps(payload(s)).encode()
        )
        metadata["exit_code"] = 1 if mode == "exit" else 0

    monkeypatch.setattr(d, "observation_process", child)
    if mode == "valid":
        checks = {}
        assert d.observe_windows(checks, SOURCE) == s
        assert checks["guard.observe"]["child_process"]["direct_worker"]
        assert checks["guard.observe"]["child_process"]["worker_reaped"]
    else:
        with pytest.raises(d.InfrastructureFailure):
            d.observe_windows({}, SOURCE)


@pytest.fixture
def native(tmp_path, monkeypatch):
    import psutil

    state = SimpleNamespace(mode=None, rounds=0, closed=[], names=[], owner_calls=0)

    def name(handle, index, buffer, size, needed):
        buffer.value = "Default"
        return True

    def pid(hwnd, target):
        state.owner_calls += 1
        target._obj.value = 10
        return (
            0
            if state.mode == "owner"
            else 30
            if state.mode != "reuse" or state.owner_calls == 1
            else 31
        )

    def classname(hwnd, buf, length):
        buf.value = "synthetic-class"
        return 15

    def enumerate_windows(handle, callback, _):
        assert handle == 123
        state.rounds += 1
        if state.mode == "enum":
            return False
        count = 257 if state.mode == "cap" else 1
        for hwnd in range(20, 20 + count):
            if not callback(hwnd, 0):
                return False
        return True

    api = SimpleNamespace(
        OpenInputDesktop=Function(lambda *a: 0 if state.mode == "open" else 123),
        CloseDesktop=Function(lambda h: state.closed.append(h) or state.mode != "close"),
        GetUserObjectInformationW=Function(name),
        GetWindowThreadProcessId=Function(pid),
        IsWindow=Function(lambda _: state.mode != "gone"),
        IsWindowVisible=Function(lambda _: False),
        GetClassNameW=Function(classname),
        GetWindow=Function(lambda *a: 0),
        EnumDesktopWindows=Function(enumerate_windows),
    )
    context = {
        "session_query_succeeded": True,
        "session_id": 2,
        "station_available": True,
        "station_is_winsta0": True,
        "thread_desktop_available": True,
        "thread_desktop_is_default": True,
    }
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *a, **k: api, raising=False)
    monkeypatch.setattr(d.ctypes, "WINFUNCTYPE", lambda *a: lambda fn: fn, raising=False)
    monkeypatch.setattr(d, "win32_error", lambda: 0)
    monkeypatch.setattr(d, "default_desktop", lambda _: None)
    monkeypatch.setattr(
        d, "desktop_context", lambda _: {**context, "station_is_winsta0": state.mode != "station"}
    )
    monkeypatch.setattr(d, "local_session_active", lambda _: state.mode != "disconnected")
    monkeypatch.setattr(d.passive, "native_context", lambda: {
        "shell_hwnd": 0, "console_hwnd": 0, "windows_directory": "C:\\Windows", "program_files": "C:\\Program Files"})
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    monkeypatch.setattr(psutil, "pids", lambda: [10])
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(create_time=lambda: 100.0, name=lambda: None if state.mode == "name-denied" else "fake.exe"))

    def process(pid, deadline):
        if state.mode == "process-denied":
            raise psutil.AccessDenied(pid)
        return {
            "pid": pid,
            "created": 100.0,
            "path": str(tmp_path / "fake.exe"),
            "sha256": "a" * 64,
            "session_id": 2,
        }

    monkeypatch.setattr(d, "observed_process", process)
    state.capture = lambda: d.native_window_observation({}, 10)
    return state


@pytest.mark.parametrize(
    "mode",
    [
        "open",
        "station",
        "disconnected",
        "enum",
        "cap",
        "owner",
        "reuse",
        "gone",
        "close",
        "name-denied",
        "process-denied",
    ],
)
def test_native_read_denial_incomplete_enum_or_identity_race_never_becomes_empty(native, mode):
    native.mode = mode
    with pytest.raises((RuntimeError, OSError)):
        native.capture()
    assert bool(native.closed) == (mode not in {"open", "station", "disconnected"})


def test_complete_native_hidden_window_owner_observed_twice_and_handle_closed(native):
    s = native.capture()
    assert s["windows"]["20"]["visible"] is False and s["processes"]["10"]["pid"] == 10
    assert native.rounds == 2 and native.closed == [123]


@pytest.mark.parametrize("change", ["program", "flag", "commit", "timeout"])
def test_observation_role_cannot_run_an_arbitrary_program_or_unbound_source(monkeypatch, change):
    args = [
        d.sys.executable,
        str(d.Path(d.__file__).resolve()),
        "--observe-windows",
        "--source-commit",
        "1" * 40,
        "--source-tree",
        "2" * 40,
    ]
    timeout = 15
    if change == "program":
        args[1] = "other.py"
    elif change == "flag":
        args[2] = "--apply"
    elif change == "commit":
        args[4] = "moving-ref"
    else:
        timeout = 30
    monkeypatch.setattr(
        d.subprocess, "run", lambda *a, **k: pytest.fail("Unreviewed child started")
    )
    with pytest.raises(ValueError):
        d.run_json(*args, role="observation", timeout=timeout)


def test_large_synthetic_setup_sized_image_is_observable_with_bounded_streaming(
    tmp_path, monkeypatch
):
    import psutil

    image = tmp_path / "synthetic-Setup.exe"
    with image.open("wb") as stream:
        stream.truncate(184105920)  # Sparse fake bytes, same length as recorded historical Setup.
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda _: SimpleNamespace(create_time=lambda: 100.0, exe=lambda: str(image)),
    )
    monkeypatch.setattr(d, "local_process_session", lambda _: 2)
    p = d.observed_process(10, d.time.monotonic() + 12)
    assert len(p["sha256"]) == 64 and p["path"] == str(image)


def test_fresh_desktop_context_types_64_bit_borrowed_handles_before_reads(monkeypatch):
    from ctypes import wintypes

    station, desktop = 2**33 + 1, 2**34 + 1

    def session(pid, out):
        out._obj.value = 2
        return True

    def name(handle, index, buf, size, needed):
        assert user.GetUserObjectInformationW.argtypes[0] is wintypes.HANDLE
        assert user.GetUserObjectInformationW.restype is wintypes.BOOL
        assert handle in {station, desktop} and index == 2
        buf.value = "WinSta0" if handle == station else "Default"
        return True

    kernel = SimpleNamespace(
        ProcessIdToSessionId=Function(session), GetCurrentThreadId=Function(lambda: 4)
    )
    user = SimpleNamespace(
        GetProcessWindowStation=Function(lambda: station),
        GetThreadDesktop=Function(lambda _: desktop),
        GetUserObjectInformationW=Function(name),
    )
    monkeypatch.setattr(
        d.ctypes, "WinDLL", lambda name, **kw: user if name == "user32" else kernel, raising=False
    )
    c = d.desktop_context()
    assert c["session_id"] == 2 and c["station_is_winsta0"] and c["thread_desktop_is_default"]


@pytest.mark.parametrize(
    "path",
    [
        r"\\server\share\image.exe",
        "//server/share/image.exe",
        r"\\?\C:\image.exe",
        r"\\.\device",
        "relative.exe",
    ],
)
def test_remote_device_and_relative_paths_are_rejected_before_file_reads(monkeypatch, path):
    monkeypatch.setattr(d.Path, "open", lambda *a, **k: pytest.fail("Remote image opened"))
    monkeypatch.setattr(d.Path, "resolve", lambda *a, **k: pytest.fail("Remote path resolved"))
    with pytest.raises(RuntimeError):
        d.local_image_path(path)


def test_observer_stage_error_envelope_preserves_fixed_code_without_content(monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_source", lambda **kw: None)

    def denied(*args):
        raise d.InfrastructureFailure("guard.window_identity", {}, PermissionError(5, "SECRET"))

    monkeypatch.setattr(d, "native_window_observation", denied)
    value = d.execute_window_observer(SOURCE)
    assert value["failure"]["stage"] == "snapshot-first"
    assert value["failure"]["infrastructure_code"] == "guard.window_identity"
    assert (
        value["failure"]["exception_kind"] == "PermissionError"
        and value["failure"]["os_error"] == 5
    )
    assert "SECRET" not in json.dumps(value)


def test_actual_direct_synthetic_observer_timeout_kills_and_reaps_worker(tmp_path, monkeypatch):
    import tempfile

    import psutil

    base = str(d.Path(d.sys._base_executable).resolve())
    script = tmp_path / "synthetic-sleeper.py"
    script.write_text("import time;time.sleep(10)\n")
    args = (base, "-I", "-S", "-B", "-c", d.OBSERVER_BOOTSTRAP, str(tmp_path), str(script))
    monkeypatch.setattr(d, "local_process_session", lambda _: 2)
    metadata = {"timeout_seconds": 0.2, "timed_out": False}
    with tempfile.TemporaryFile() as outgoing, tempfile.TemporaryFile() as errors:
        d.observation_process(args, metadata, outgoing, errors)
    assert (
        metadata["timed_out"]
        and metadata["direct_worker"]
        and metadata["worker_terminated"]
        and metadata["worker_reaped"]
    )
    assert not psutil.pid_exists(metadata["worker_pid"])


def test_known_redirector_command_never_starts_a_potential_surviving_worker(monkeypatch):
    # A venv launcher-only timeout would leave this synthetic worker alive.
    # The corrected role rejects that startup method before launching either PID.
    state = {"launcher_started": False, "worker_alive": False}

    def wrong_launcher(*a, **k):
        state.update(launcher_started=True, worker_alive=True)
        pytest.fail("Redirector could orphan worker")

    monkeypatch.setattr(d.subprocess, "Popen", wrong_launcher)
    args = (
        d.sys.executable,
        str(d.Path(d.__file__).resolve()),
        "--observe-windows",
        "--source-commit",
        SOURCE["commit"],
        "--source-tree",
        SOURCE["tree"],
    )
    with pytest.raises(ValueError):
        d.run_json(*args, role="observation", timeout=15)
    assert not any(state.values())


def test_fixed_failure_envelope_roundtrip_retains_stage_code_and_reaped_worker(monkeypatch):
    command = (
        "/synthetic/base-python",
        "-I",
        "-S",
        "-B",
        "-c",
        d.OBSERVER_BOOTSTRAP,
        "/synthetic/venv-site",
        str(d.Path(d.__file__).resolve()),
        "--observe-windows",
        "--source-commit",
        SOURCE["commit"],
        "--source-tree",
        SOURCE["tree"],
    )
    monkeypatch.setattr(d, "observation_command", lambda _: command)

    def child(args, metadata, outgoing, errors):
        metadata.update(exit_code=1, worker_reaped=True, direct_worker=True, worker_pid=99)
        errors.write(b"SECRET-error-content")
        outgoing.write(
            json.dumps(
                {
                    "schema": d.WINDOW_OBSERVATION_SCHEMA,
                    "failure": {
                        "stage": "snapshot-second",
                        "infrastructure_code": "guard.window_identity",
                        "exception_kind": "AccessDenied",
                        "os_error": 5,
                    },
                }
            ).encode()
        )

    monkeypatch.setattr(d, "observation_process", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json(*command, role="observation", timeout=15)
    x = caught.value.receipt
    assert x["diagnostic_code"] == "child.observation_failed"
    assert (
        x["child_process"]["observer_stage"] == "snapshot-second"
        and x["child_process"]["worker_reaped"]
    )
    assert "SECRET" not in json.dumps(x)


@pytest.mark.parametrize("mode", ["remote-drive", "reparse", "denied", "valid"])
def test_windows_local_volume_and_each_component_checked_without_following_reparse(
    monkeypatch, mode
):
    from pathlib import PureWindowsPath

    reads = []

    def attrs(path):
        reads.append(path)
        if path.lower() == r"c:\pivot":
            return 0x400 if mode == "reparse" else 0xFFFFFFFF if mode == "denied" else 0x10
        return 0x80

    api = SimpleNamespace(
        GetDriveTypeW=Function(lambda _: 4 if mode == "remote-drive" else 3),
        GetFileAttributesW=Function(attrs),
    )
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d, "Path", PureWindowsPath)
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *a, **kw: api, raising=False)
    if mode == "valid":
        assert str(d.local_image_path(r"C:\pivot\image.exe")) == r"C:\pivot\image.exe"
    else:
        with pytest.raises(RuntimeError):
            d.local_image_path(r"C:\pivot\image.exe")
        assert r"C:\pivot\image.exe" not in reads


def test_isolated_direct_bootstrap_appends_only_site_without_pth_or_bytecode(tmp_path):
    site = tmp_path / "fake-site"
    site.mkdir()
    (site / "collector_fake.py").write_text("VALUE = 42\n")
    marker = tmp_path / "pth-executed"
    (site / "evil.pth").write_text(
        "import pathlib; pathlib.Path(" + repr(str(marker)) + ").touch()\n"
    )
    script = tmp_path / "synthetic observer 雲.py"
    script.write_text(
        "import collector_fake,json,sys; print(json.dumps({'value':collector_fake.VALUE,'site':sys.path[-1],'readonly':sys.dont_write_bytecode,'prefix':sys.prefix}))\n"
    )
    base = str(d.Path(d.sys._base_executable).resolve())
    ready, ack = tmp_path / "ready", tmp_path / "ack"
    ack.write_text("synthetic-nonce")
    env = {**d.os.environ, "COSTFLOW_OBSERVER_READY": str(ready), "COSTFLOW_OBSERVER_ACK": str(ack),
           "COSTFLOW_OBSERVER_NONCE": "synthetic-nonce"}
    result = subprocess.run(
        [base, "-I", "-S", "-B", "-c", d.OBSERVER_BOOTSTRAP, str(site), str(script)],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=5,
        check=True,
    )
    value = json.loads(result.stdout)
    assert value["value"] == 42 and value["site"] == str(site) and value["readonly"]
    assert not marker.exists() and not list(site.glob("__pycache__"))


@pytest.mark.parametrize("placement", ["adjacent-cfg", "parent-cfg", "exe-pth", "dll-pth", "none"])
def test_getpath_cfg_and_adjacent_executable_or_library_overrides_block(tmp_path, placement):
    home = tmp_path / "base"
    binary_dir = home / "bin"
    binary_dir.mkdir(parents=True)
    base = binary_dir / "python.exe"
    base.write_bytes(b"synthetic-only")
    locations = {
        "adjacent-cfg": binary_dir / "pyvenv.cfg",
        "parent-cfg": home / "pyvenv.cfg",
        "exe-pth": binary_dir / "python._pth",
        "dll-pth": binary_dir / "python313._pth",
    }
    if placement != "none":
        locations[placement].write_text("import site\n")
    assert d.observer_path_overrides(base) == (placement != "none")


@pytest.mark.parametrize("mode,code,kind", [
    ("enumerate", "snapshot.names.enumerate", "AccessDenied"),
    ("gone", "snapshot.names.process", "NoSuchProcess"),
    ("birth-denied", "snapshot.names.birth_read", "AccessDenied"),
    ("name-denied", "snapshot.names.read", "AccessDenied"),
    ("zombie", "snapshot.names.read", "ZombieProcess"),
    ("none", "snapshot.names.type", "RuntimeError"),
    ("empty", "snapshot.names.type", "RuntimeError"),
    ("long", "snapshot.names.type", "RuntimeError"),
    ("pid-bool", "snapshot.names.pid", "RuntimeError"),
    ("duplicate", "snapshot.names.duplicate", "RuntimeError"),
    ("birth-bool", "snapshot.names.birth_type", "RuntimeError"),
    ("reused", "snapshot.names.identity_changed", "RuntimeError"),
    ("readback-gone", "snapshot.names.process", "NoSuchProcess"),
])
def test_fresh_process_name_failures_keep_exact_predicate_and_exception(monkeypatch, mode, code, kind):
    import psutil

    created = []

    def pids():
        if mode == "enumerate":
            raise psutil.AccessDenied(42)
        return [True] if mode == "pid-bool" else [42, 42] if mode == "duplicate" else [42]

    def process(pid):
        created.append(pid)
        if mode == "gone" or mode == "readback-gone" and len(created) == 2:
            raise psutil.NoSuchProcess(pid)

        def birth():
            if mode == "birth-denied":
                raise psutil.AccessDenied(pid)
            return True if mode == "birth-bool" else 101.0 if mode == "reused" and len(created) == 2 else 100.0

        def name():
            if mode == "name-denied":
                raise psutil.AccessDenied(pid)
            if mode == "zombie":
                raise psutil.ZombieProcess(pid)
            return None if mode == "none" else "" if mode == "empty" else "x" * 257 if mode == "long" else "synthetic.exe"
        return SimpleNamespace(create_time=birth, name=name)

    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.security_process_names(SimpleNamespace(pids=pids, Process=process), 12)
    assert {key: caught.value.receipt[key] for key in ("observer_primitive", "exception_kind", "os_error")} == {"observer_primitive": code, "exception_kind": kind, "os_error": None}
    assert d.valid_name_scan(caught.value.receipt["name_scan"])
    assert "synthetic.exe" not in json.dumps(caught.value.receipt)


def test_fresh_process_name_reads_include_idle_pid_and_never_use_iterator_cache(monkeypatch):
    created = []

    def process(pid):
        created.append(pid)
        return SimpleNamespace(create_time=lambda: 0.0 if pid == 0 and d.sys.platform == "win32" else 100.0,
            name=lambda: "CONSENT.EXE" if pid == 42 else "System Idle Process" if pid == 0 else "System")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    result = d.security_process_names(SimpleNamespace(__version__="7.2.2", pids=lambda: [0, 4, 42], Process=process), 12)
    assert created == [0, 0, 4, 4, 42, 42] and result["consent.exe"] == [42]
    assert sum(map(len, result.values())) == 1


def test_worker_failure_preserves_completed_checkpoints_and_close_debt(monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda source: None)

    def snapshot(checks, deadline):
        checks.update({"guard.scan": {"state": "complete", "attempts": 1, "conditions": {"pid": 987}},
                       "desktop.close": {"state": "failed", "attempts": 1}})
        error = d.ObserverPrimitiveFailure("snapshot.names.read")
        error.receipt["observer_cleanup_primitive"] = "snapshot.desktop.close"
        raise d.InfrastructureFailure("guard.scan", {}, error)
    monkeypatch.setattr(d, "native_window_observation", snapshot)
    result = d.execute_window_observer(SOURCE)
    failure = result["failure"]
    assert failure["stage"] == "snapshot-first" and failure["observer_primitive"] == "snapshot.names.read"
    assert failure["observer_cleanup_primitive"] == "snapshot.desktop.close"
    assert failure["check_states"] == {"guard.scan": {"state": "complete", "attempts": 1},
                                       "desktop.close": {"state": "failed", "attempts": 1}}
    assert "987" not in json.dumps(result)


@pytest.mark.parametrize("field,value,code", [
    ("active", 1, "snapshot.validate.snapshot.06"),
    ("session_id", True, "snapshot.validate.snapshot.04"),
    ("windows", [], "snapshot.validate.snapshot.07"),
    ("processes", [], "snapshot.validate.snapshot.09"),
    ("security", [], "snapshot.validate.snapshot.11"),
])
def test_snapshot_field_predicates_remain_strict(tmp_path, field, value, code):
    data = payload(snapshot(tmp_path, name=None))
    data["snapshots"][0][field] = value
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.validate_window_observation(data, SOURCE)
    assert caught.value.code == code


def test_snapshot_only_capture_has_no_product_side_effects_and_guard_blocks_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    readbacks = []
    monkeypatch.setattr(d, "selfcheck_source", lambda source: readbacks.append(source))
    baseline = snapshot(tmp_path, name="unreviewed.exe", hwnd=True, visible=True)
    monkeypatch.setattr(d, "observe_windows", lambda checks, source: copy.deepcopy(baseline))

    def forbidden(*args, **kwargs):
        pytest.fail("Product/profile/install boundary was reached")
    for name in ("execute", "execute_probe", "validate", "repository_fixture"):
        monkeypatch.setattr(d, name, forbidden)
    result = d.window_snapshot_diagnostic(SOURCE, str(tmp_path / "capture"))
    assert not result["passed"] and result["failure"]["infrastructure_code"] == "guard.new_owner"
    assert result["failure"]["observer_primitive"] in d.OBSERVER_PRIMITIVES
    assert readbacks == [SOURCE, SOURCE]
    assert all(result[k] is False for k in ("product_assets_accessed", "product_executed", "profile_accessed", "trust_store_changed", "private_key_used", "release_qualified"))
    assert json.loads((tmp_path / "capture" / "receipt.json").read_text()) == result


@pytest.mark.parametrize("bad", [[], {}, True, "unknown"])
def test_malformed_child_identifiers_never_raise_typeerror_or_leak(bad):
    error = d.HistoricalChildFailure("child.observation_failed", {"observer_stage": bad, "infrastructure_code": bad,
        "check_states": {"unknown": {"state": "complete", "attempts": 1}}, "worker_image_path": "private"})
    assert "observer_stage" not in error.receipt["child_process"]
    assert "infrastructure_code" not in error.receipt["child_process"]
    assert "check_states" not in error.receipt["child_process"]
    assert "private" not in json.dumps(d.public_failure_summary(error.receipt))


@pytest.mark.parametrize("mode,code", [("station-handle", "snapshot.context.station_handle"),
    ("station-name", "snapshot.context.station_name"), ("station-kind", "snapshot.context.station_kind"),
    ("thread-handle", "snapshot.context.thread_handle"), ("thread-name", "snapshot.context.thread_name"),
    ("thread-kind", "snapshot.context.thread_kind"), ("thread-id", "snapshot.context.thread_id"),
    ("session", "snapshot.context.session")])
def test_station_and_thread_context_reads_have_distinct_predicates(monkeypatch, mode, code):
    def name(handle, index, out, size, needed):
        prefix = "station" if handle == 11 else "thread"
        out.value = "unexpected" if mode == prefix + "-kind" else "WinSta0" if prefix == "station" else "Default"
        return mode != prefix + "-name"

    def session(pid, out):
        out._obj.value = 2
        return mode != "session"
    api = SimpleNamespace(GetUserObjectInformationW=Function(name),
        GetProcessWindowStation=Function(lambda: 0 if mode == "station-handle" else 11),
        GetThreadDesktop=Function(lambda thread: 0 if mode == "thread-handle" else 22))
    kernel = SimpleNamespace(ProcessIdToSessionId=Function(session), GetCurrentThreadId=Function(lambda: 0 if mode == "thread-id" else 33))
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda name, **kw: kernel if name == "kernel32" else api, raising=False)
    monkeypatch.setattr(d, "win32_error", lambda: 5)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.desktop_context(api)
    assert caught.value.code == code
    if mode.endswith(("-handle", "-name")) or mode == "session":
        assert caught.value.receipt["os_error"] == 5
    assert "unexpected" not in json.dumps(caught.value.receipt)


def test_default_desktop_first_name_failure_keeps_failed_close_debt(monkeypatch):
    def name(*args):
        raise OSError(5, "private-read")
    api = SimpleNamespace(OpenInputDesktop=Function(lambda *args: 11),
        GetUserObjectInformationW=Function(name), CloseDesktop=Function(lambda *args: False))
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *args, **kw: api, raising=False)
    monkeypatch.setattr(d, "desktop_context", lambda api: {})
    checks = {}
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.default_desktop(checks)
    assert caught.value.code == "snapshot.desktop.name"
    assert caught.value.receipt["observer_cleanup_primitive"] == "snapshot.desktop.close"
    assert checks["desktop.close"]["state"] == "failed"


def test_session_first_query_failure_keeps_free_debt(monkeypatch):
    held = ctypes.c_int(0)

    def query(server, session, kind, buffer, size):
        buffer._obj.value = ctypes.addressof(held)
        return False

    def free(buffer):
        raise OSError(5, "private-free")
    api = SimpleNamespace(WTSQuerySessionInformationW=Function(query), WTSFreeMemory=Function(free))
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *args, **kw: api, raising=False)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.local_session_active(2)
    assert caught.value.code == "snapshot.session.query"
    assert caught.value.receipt["observer_cleanup_primitive"] == "snapshot.session.free"


def test_process_enumeration_changed_coverage_is_incomplete(monkeypatch):
    enumerations = iter([[4], [4, 42]])
    mock = SimpleNamespace(__version__="7.2.2", pids=lambda: next(enumerations), Process=lambda pid: SimpleNamespace(create_time=lambda: 100.0, name=lambda: "System"))
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.security_process_names(mock, 12)
    assert caught.value.code == "snapshot.names.enumeration_stable"


@pytest.mark.parametrize("group,field", [(group, field) for group in ("window", "process", "context", "metadata", "uia", "signer") for field in d.STABILITY_FIELDS[group]])
def test_stability_diagnostic_identifies_changed_fixed_field_and_still_blocks(group, field):
    before = {name: "unchanged" for name in d.STABILITY_FIELDS[group]}
    after = copy.deepcopy(before)
    after[field] = "changed-private"
    with pytest.raises(d.InfrastructureFailure) as caught:
        d.require_stable({}, "guard.snapshot", before, after, group)
    code = caught.value.receipt["observer_primitive"]
    assert code == ("snapshot.stable.uia.coverage" if group == "metadata" and field == "uia" else f"snapshot.stable.{group}.{field}")
    assert "changed-private" not in json.dumps(caught.value.receipt)


def test_snapshot_capture_launch_failure_is_attempted_without_completed_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda source: None)
    monkeypatch.setattr(d, "observe_windows", lambda *args: (_ for _ in ()).throw(d.InfrastructureFailure("guard.observe", {}, d.ObserverPrimitiveFailure("worker.start"))))
    result = d.window_snapshot_diagnostic(SOURCE, str(tmp_path / "capture"))
    assert result["window_observation_attempted"] and not result["window_observation_executed"]
    assert not result["passed"] and "baseline" not in result and "current" not in result


def test_observer_source_commands_use_three_second_cap_and_restore_global(monkeypatch, tmp_path):
    caps = []
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_source", lambda **source: caps.append(d.cloud_dev.GIT_PREFLIGHT_TIMEOUT))
    monkeypatch.setattr(d, "native_window_observation", lambda *args: snapshot(tmp_path, name=None))
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    previous = d.cloud_dev.GIT_PREFLIGHT_TIMEOUT
    assert "failure" not in d.execute_window_observer(SOURCE)
    assert caps == [3, 3] and d.cloud_dev.GIT_PREFLIGHT_TIMEOUT == previous


@pytest.mark.parametrize("bad", [[], {}, True, None, "unknown"])
def test_malformed_worker_checkpoint_state_is_rejected_without_typeerror(bad):
    assert not d.valid_check_states({"guard.scan": {"state": bad, "attempts": 1}})


@pytest.mark.parametrize("mutation", [None, "stage", "code", "kind", "primitive", "cleanup", "state", "extra"])
def test_child_failure_envelope_retains_only_valid_fixed_checkpoints_and_cleanup(monkeypatch, mutation):
    command = ("/synthetic/python", "-I", "-S", "-B", "-c", d.OBSERVER_BOOTSTRAP,
               "/synthetic/site", "/synthetic/observer.py", "--observe-windows",
               "--source-commit", SOURCE["commit"], "--source-tree", SOURCE["tree"])
    monkeypatch.setattr(d, "observation_command", lambda source: command)
    failure = {"stage": "snapshot-first", "infrastructure_code": "guard.scan", "exception_kind": "AccessDenied",
               "os_error": None, "observer_primitive": "snapshot.names.read",
               "observer_cleanup_primitive": "snapshot.desktop.close",
               "check_states": {"guard.scan": {"state": "failed", "attempts": 1}}}
    field = {"stage": "stage", "code": "infrastructure_code", "kind": "exception_kind", "primitive": "observer_primitive", "cleanup": "observer_cleanup_primitive"}.get(mutation)
    if field:
        failure[field] = ["private-malformed"]
    elif mutation == "state":
        failure["check_states"]["guard.scan"]["state"] = []
    elif mutation == "extra":
        failure["private-extra"] = "private-value"

    def child(args, metadata, outgoing, errors):
        metadata.update(exit_code=1, worker_reaped=True)
        outgoing.write(json.dumps({"schema": d.WINDOW_OBSERVATION_SCHEMA, "failure": failure}).encode())
    monkeypatch.setattr(d, "observation_process", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json(*command, role="observation", timeout=15)
    receipt = caught.value.receipt
    if mutation is None:
        assert receipt["diagnostic_code"] == "child.observation_failed"
        assert receipt["child_process"]["check_states"] == failure["check_states"]
        assert receipt["child_process"]["observer_cleanup_primitive"] == "snapshot.desktop.close"
        assert receipt["child_process"]["exception_kind"] == "AccessDenied"
    else:
        assert receipt["diagnostic_code"] == "child.exit"
        assert receipt["child_process"]["observer_primitive"] == "snapshot.json.failure"
    assert "private" not in json.dumps(d.public_failure_summary(receipt))


@pytest.mark.parametrize("system_birth", [0.0, 100.0])
def test_pinned_windows_system_placeholders_and_full_warning_scan(monkeypatch, system_birth):
    created = []
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)

    def process(pid):
        created.append(pid)
        return SimpleNamespace(create_time=lambda: 0.0 if pid == 0 else system_birth if pid == 4 else 100.0,
            name=lambda: "System Idle Process" if pid == 0 else "System" if pid == 4 else "SMARTSCREEN.EXE")
    mock = SimpleNamespace(__version__="7.2.2", pids=lambda: [0, 4, 42], Process=process)
    result = d.security_process_names(mock, 12)
    assert created == [0, 0, 4, 4, 42, 42]
    assert result["smartscreen.exe"] == [42] and sum(map(len, result.values())) == 1


@pytest.mark.parametrize("pid,before,after,code,value_kind", [
    (0, 0.0, 1.0, "snapshot.names.birth_readback_sentinel", "finite-positive"),
    (0, -1.0, -1.0, "snapshot.names.birth_sentinel", "finite-negative"),
    (0, True, True, "snapshot.names.birth_type", "wrong-type"),
    (4, 0.0, 100.0, "snapshot.names.identity_changed", "finite-positive"),
    (4, 100.0, 0.0, "snapshot.names.identity_changed", "finite-zero"),
    (4, -1.0, -1.0, "snapshot.names.birth_sentinel", "finite-negative"),
    (42, 0.0, 0.0, "snapshot.names.birth_positive", "finite-zero"),
    (42, -1.0, -1.0, "snapshot.names.birth_positive", "finite-negative"),
    (42, 100.0, 0.0, "snapshot.names.birth_readback_positive", "finite-zero"),
    (42, 100.0, 101.0, "snapshot.names.identity_changed", "finite-positive"),
    (42, float("nan"), 100.0, "snapshot.names.birth_finite", "nonfinite"),
    (42, 100.0, float("inf"), "snapshot.names.birth_readback_finite", "nonfinite"),
    (42, 10**1000, 100.0, "snapshot.names.birth_finite", "unrepresentable"),
    (42, [], 100.0, "snapshot.names.birth_type", "wrong-type"),
])
def test_placeholder_sentinel_never_relaxes_ordinary_or_changing_birth(monkeypatch, pid, before, after, code, value_kind):
    created = []
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)

    def process(process_pid):
        created.append(process_pid)
        return SimpleNamespace(create_time=lambda: before if len(created) == 1 else after,
            name=lambda: "System Idle Process" if pid == 0 else "System" if pid == 4 else "synthetic.exe")
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.security_process_names(SimpleNamespace(__version__="7.2.2", pids=lambda: [pid], Process=process), 12)
    assert caught.value.code == code
    facts = caught.value.receipt["name_scan"]
    assert d.valid_name_scan(facts)
    assert facts["pid_category"] == ("windows-idle-placeholder" if pid == 0 else "windows-system-placeholder" if pid == 4 else "ordinary")
    field = "readback_value" if len(created) == 2 else "birth_value"
    assert facts[field] == value_kind
    assert "synthetic.exe" not in json.dumps(caught.value.receipt)


@pytest.mark.parametrize("pid", [0, 4, 42])
@pytest.mark.parametrize("phase", ["first-process", "first-birth", "first-name", "second-process", "second-birth", "second-name"])
@pytest.mark.parametrize("error_kind", ["denial", "exit"])
def test_no_placeholder_or_ordinary_denial_or_exit_is_ignored(monkeypatch, pid, phase, error_kind):
    import psutil

    created = []
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)

    def fail():
        raise psutil.AccessDenied(pid) if error_kind == "denial" else psutil.NoSuchProcess(pid)

    def process(process_pid):
        created.append(process_pid)
        round_name = "first" if len(created) == 1 else "second"
        if phase == round_name + "-process":
            fail()

        def birth():
            if phase == round_name + "-birth":
                fail()
            return 0.0 if pid in (0, 4) else 100.0

        def name():
            if phase == round_name + "-name":
                fail()
            return "System Idle Process" if pid == 0 else "System" if pid == 4 else "consent.exe"
        return SimpleNamespace(create_time=birth, name=name)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.security_process_names(SimpleNamespace(__version__="7.2.2", pids=lambda: [pid], Process=process), 12)
    expected = {"first-process": "snapshot.names.process", "first-birth": "snapshot.names.birth_read",
        "first-name": "snapshot.names.read", "second-process": "snapshot.names.process",
        "second-birth": "snapshot.names.birth_readback_read", "second-name": "snapshot.names.name_readback"}
    assert caught.value.code == expected[phase]
    assert caught.value.receipt["exception_kind"] == ("AccessDenied" if error_kind == "denial" else "NoSuchProcess")
    assert d.valid_name_scan(caught.value.receipt["name_scan"])


@pytest.mark.parametrize("pid", [0, 4, 42])
def test_process_name_change_or_wrong_system_name_stays_blocking(monkeypatch, pid):
    created = []
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)

    def process(process_pid):
        created.append(process_pid)
        return SimpleNamespace(create_time=lambda: 0.0 if pid in (0, 4) else 100.0,
            name=lambda: "consent.exe" if pid in (0, 4) or len(created) == 1 else "benign.exe")
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.security_process_names(SimpleNamespace(__version__="7.2.2", pids=lambda: [pid], Process=process), 12)
    assert caught.value.code == ("snapshot.names.name_changed" if pid == 42 else "snapshot.names.placeholder_name")


@pytest.mark.parametrize("bad_version", [None, "7.2.1", "7.3.0", True])
def test_placeholder_semantics_are_bound_to_pinned_psutil(monkeypatch, bad_version):
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    mock = SimpleNamespace(__version__=bad_version, pids=lambda: [0], Process=lambda pid: pytest.fail("unqualified placeholder read"))
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.security_process_names(mock, 12)
    assert caught.value.code == "snapshot.names.placeholder_runtime"


def test_zero_sentinel_facts_roundtrip_without_pid_name_or_time(monkeypatch):
    facts = {"pid_category": "windows-idle-placeholder", "birth_value": "finite-zero", "readback_value": "unread",
             "name_valid": None, "readback_name_matches": None, "placeholder_name_matches": None}
    command = ("/synthetic/python", "-I", "-S", "-B", "-c", d.OBSERVER_BOOTSTRAP, "/synthetic/site",
               "/synthetic/observer.py", "--observe-windows", "--source-commit", SOURCE["commit"], "--source-tree", SOURCE["tree"])
    monkeypatch.setattr(d, "observation_command", lambda source: command)
    failure = {"stage": "snapshot-first", "infrastructure_code": "guard.scan", "exception_kind": "RuntimeError",
               "os_error": None, "observer_primitive": "snapshot.names.birth_positive", "name_scan": facts}

    def child(args, metadata, outgoing, errors):
        outgoing.write(json.dumps({"schema": d.WINDOW_OBSERVATION_SCHEMA, "failure": failure}).encode())
        metadata.update(exit_code=1, worker_reaped=True)
    monkeypatch.setattr(d, "observation_process", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json(*command, role="observation", timeout=15)
    assert caught.value.receipt["child_process"]["name_scan"] == facts
    assert "name_scan" not in d.public_failure_summary(caught.value.receipt)


def test_real_census_failure_facts_survive_worker_envelope(monkeypatch):
    monkeypatch.setattr(d.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(d.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda source: None)
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)

    def snapshot(checks, deadline):
        try:
            d.security_process_names(SimpleNamespace(__version__="7.2.2", pids=lambda: [42],
                Process=lambda pid: SimpleNamespace(create_time=lambda: 0.0, name=lambda: "consent.exe")), deadline)
        except d.ObserverPrimitiveFailure as exc:
            raise d.InfrastructureFailure("guard.scan", checks, exc) from None
    monkeypatch.setattr(d, "native_window_observation", snapshot)
    result = d.execute_window_observer(SOURCE)
    assert result["failure"]["observer_primitive"] == "snapshot.names.birth_positive"
    assert result["failure"]["name_scan"] == {
        "pid_category": "ordinary", "birth_value": "finite-zero", "readback_value": "unread",
        "name_valid": None, "readback_name_matches": None, "placeholder_name_matches": None}


@pytest.mark.parametrize("field,value", [("pid_category", "PID-12345"), ("birth_value", 12345.67),
    ("readback_value", []), ("name_valid", "private-name"), ("readback_name_matches", 1), ("placeholder_name_matches", {})])
def test_name_scan_facts_reject_raw_values_and_nonfixed_shapes(field, value):
    facts = {"pid_category": "ordinary", "birth_value": "finite-positive", "readback_value": "finite-positive",
             "name_valid": True, "readback_name_matches": True, "placeholder_name_matches": None}
    facts[field] = value
    assert not d.valid_name_scan(facts)
    receipt = d.HistoricalChildFailure("child.observation_failed", {"name_scan": facts}).receipt
    assert "name_scan" not in receipt["child_process"]


def test_actual_pinned_windows_fallback_body_drives_complete_census(monkeypatch):
    """Run the installed7.2.2 Windows bodies with synthetic native return values."""
    import ast
    import os
    from pathlib import Path

    import psutil

    assert psutil.__version__ == "7.2.2"
    tree = ast.parse(Path(psutil.__file__).with_name("_pswindows.py").read_text())
    process_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Process")
    functions = [copy.deepcopy(next(node for node in process_class.body if isinstance(node, ast.FunctionDef) and node.name == name))
                 for name in ("create_time", "name")]
    for node in functions:
        node.decorator_list = []
    events = []

    def native_times(pid):
        events.append(("times", pid))
        if pid in (0, 4):
            raise PermissionError(5, "synthetic-native-denial-with-library-fallback")
        return 0.0, 0.0, 100.0
    env = {"cext": SimpleNamespace(proc_times=native_times), "is_permission_err": lambda err: isinstance(err, PermissionError),
           "debug": lambda message: None, "pinfo_map": {"create_time": 4}, "os": os}
    exec(compile(ast.Module(body=functions, type_ignores=[]), "pinned-psutil-windows-bodies", "exec"), env)

    def public_process(pid):
        def fallback():
            events.append(("fallback", pid))
            return [0, 0, 0, 0, 0.0]
        low = SimpleNamespace(pid=pid, _proc_info=fallback, exe=lambda: "/synthetic/smartscreen.exe")
        return SimpleNamespace(create_time=lambda: env["create_time"](low), name=lambda: env["name"](low))
    monkeypatch.setattr(d.sys, "platform", "win32")
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    result = d.security_process_names(SimpleNamespace(__version__=psutil.__version__, pids=lambda: [0, 4, 42], Process=public_process), 12)
    assert result["smartscreen.exe"] == [42]
    assert events == [("times", 0), ("fallback", 0), ("times", 0), ("fallback", 0),
                      ("times", 4), ("fallback", 4), ("times", 4), ("fallback", 4), ("times", 42), ("times", 42)]


def test_non_target_inventory_churn_and_unbound_name_remain_unqualified(monkeypatch):
    import psutil
    calls = iter([[10, 11, 12, 13], [10, 11, 13]])
    backend = SimpleNamespace(pids=lambda: next(calls), NoSuchProcess=psutil.NoSuchProcess,
        AccessDenied=psutil.AccessDenied, Process=lambda pid: SimpleNamespace(name=lambda: {11: "", 12: "svchost.exe", 13: "smartscreen.exe"}[pid]))
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    value = d.non_target_inventory(backend, {10}, 10)
    d.validate_non_target_inventory(value)
    assert value["unqualified"] == 3 and value["unreadable_name"] == 1 and value["removed"] == 1
    assert value["named_security_counts"]["smartscreen.exe"] == 1
    assert value["warning_absence_qualified"] is False


def test_owner_scoped_scan_does_not_reinterpret_global_census(monkeypatch):
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    backend = SimpleNamespace(pids=lambda: (_ for _ in ()).throw(AssertionError("global scan forbidden")),
        Process=lambda pid: SimpleNamespace(create_time=lambda: 100.0, name=lambda: "explorer.exe"))
    assert d.security_process_names(backend, 10, owner_pids={10}) == {role: [] for role in d.SECURITY_PROCESSES}


@pytest.mark.parametrize("fault", [None, "birth", "path", "parent", "parent-birth", "parent-path", "hash", "reused", "readback-parent"])
def test_owned_identity_binding_has_fresh_lineage_hash_and_readback(tmp_path, monkeypatch, fault):
    path, parent_path = tmp_path / "Setup.exe", tmp_path / "python.exe"
    state = {"after": False}
    def process(pid):
        parent = pid == 1
        birth = 10.0 if parent else -1 if fault == "birth" else 20.0
        if parent and fault == "parent-birth":
            birth += 1
        if not parent and state["after"] and fault == "reused":
            birth += 1
        image = parent_path if parent else path
        if (parent and fault == "parent-path") or (not parent and fault == "path"):
            image = tmp_path / "foreign.exe"
        ppid = 99 if fault == "parent" or state["after"] and fault == "readback-parent" else 1
        return SimpleNamespace(pid=pid, create_time=lambda: birth, exe=lambda: str(image), ppid=lambda: ppid)
    def bound(*args):
        state["after"] = True
        if fault == "hash":
            raise RuntimeError("synthetic hash mismatch")
    monkeypatch.setattr(d.signatures, "_bound_file", bound)
    backend = SimpleNamespace(Process=process)
    def action():
        return d.bind_owned_process(backend, process(2), path, {"bytes": 1, "sha256": "a" * 64}, 1, (10.0, parent_path), {})
    if fault:
        with pytest.raises(d.InfrastructureFailure):
            action()
    else:
        assert action() == (20.0, path)


@pytest.mark.parametrize("fault", [None, "open", "pid", "times", "zero", "image", "capacity", "launcher", "readback", "close-debt"])
def test_native_owned_handle_matches_popen_anchor_and_closes_failed_acquisition(tmp_path, monkeypatch, fault):
    path = tmp_path / "Setup.exe"
    path.write_bytes(b"synthetic")
    closed, reads = [], {1: 0, 2: 0}
    def times(handle, created, *_):
        reads[handle] += 1
        created._obj.low = 0 if fault == "zero" else 101 if handle == 2 and fault == "launcher" or reads[handle] > 1 and fault == "readback" else 100
        created._obj.high = 0
        return fault != "times"
    def image(handle, flags, text, count):
        assert flags == 0 and count._obj.value == 1024
        text.value = str(path)
        count._obj.value = 1024 if fault == "capacity" else len(str(path))
        return fault != "image"
    api = SimpleNamespace(OpenProcess=Function(lambda access, inherit, pid: 0 if fault == "open" else 1),
        CloseHandle=Function(lambda handle: closed.append(handle) or fault != "close-debt"),
        GetProcessId=Function(lambda handle: 8 if fault in {"pid", "close-debt"} else 7),
        GetProcessTimes=Function(times), QueryFullProcessImageNameW=Function(image),
        GetDriveTypeW=Function(lambda _: 3), GetFileAttributesW=Function(lambda _: 0x80))
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *args, **kwargs: api, raising=False)
    if fault:
        with pytest.raises(d.ObserverPrimitiveFailure) as caught:
            d.hold_owned_handle(7, path, SimpleNamespace(_handle=2))
        assert closed == ([] if fault == "open" else [1])
        assert caught.value.code == {
            "open": "owned.handle.open", "pid": "owned.handle.binding",
            "times": "owned.handle.times", "zero": "owned.handle.times",
            "image": "owned.handle.image", "capacity": "owned.handle.image",
            "launcher": "owned.handle.binding", "readback": "owned.handle.binding",
            "close-debt": "owned.handle.binding",
        }[fault]
        if fault == "close-debt":
            assert caught.value.code == "owned.handle.binding"
            assert caught.value.receipt["observer_cleanup_primitive"] == "owned.handle.close"
    else:
        binding = d.hold_owned_handle(7, path, SimpleNamespace(_handle=2))
        assert binding["identity"] == {"pid": 7, "creation": 100, "path": path}
        assert closed == []
        d.close_owned_handle(binding)
        assert closed == [1]
    assert api.OpenProcess.restype is ctypes.c_void_p
    if fault != "open":
        assert api.GetProcessTimes.argtypes[0] is ctypes.c_void_p


@pytest.mark.parametrize("fault", [None, "open", "pid", "times", "zero", "image", "capacity", "launcher", "readback", "close-debt"])
def test_windows_handle_mock_reaches_original_binding_and_cleanup(monkeypatch, fault):
    from pathlib import PureWindowsPath

    class WindowsPath(PureWindowsPath):
        def resolve(self, strict=False):
            assert strict and self.is_absolute()
            return self

        def write_bytes(self, raw):
            assert raw == b"synthetic"
            return len(raw)

    monkeypatch.setattr(d, "sys", SimpleNamespace(**{**vars(d.sys), "platform": "win32"}))
    monkeypatch.setattr(d, "Path", WindowsPath)
    test_native_owned_handle_matches_popen_anchor_and_closes_failed_acquisition(
        WindowsPath("C:/synthetic"), monkeypatch, fault)


def test_windows_placeholder_mocks_reach_fresh_reads_and_enumeration_failure(monkeypatch):
    monkeypatch.setattr(d, "sys", SimpleNamespace(**{**vars(d.sys), "platform": "win32"}))
    test_fresh_process_name_reads_include_idle_pid_and_never_use_iterator_cache(monkeypatch)
    test_process_enumeration_changed_coverage_is_incomplete(monkeypatch)


def test_only_non_target_inventory_variation_is_telemetry_and_both_reads_survive(tmp_path):
    value = payload(snapshot(tmp_path, name=None))
    first = {"scope": "no-enumerated-default-root-non-target", "observed": 2, "unqualified": 2,
        "unreadable_name": 1, "added": 0, "removed": 1, "named_security_counts": {role: 0 for role in d.SECURITY_PROCESSES},
        "warning_absence_qualified": False}
    second = {**first, "observed": 1, "unqualified": 1, "removed": 0}
    value["snapshots"][0]["non_target_inventory"] = first
    value["snapshots"][1]["non_target_inventory"] = second
    result = d.validate_window_observation(value, SOURCE)
    assert result["non_target_inventory"] == first and result["non_target_inventory_readback"] == second
    d.guard_window_scope(result, result, "silent-install", {}, tmp_path / "CostFlow.exe", "a" * 64, {})
    value["snapshots"][1]["active"] = False
    with pytest.raises(d.ObserverPrimitiveFailure):
        d.validate_window_observation(value, SOURCE)


@pytest.mark.parametrize("fault", ["scope", "qualified", "extra", "bool", "unreadable", "missing-readback"])
def test_inventory_telemetry_has_closed_unqualified_bounded_schema(tmp_path, fault):
    value = payload(snapshot(tmp_path, name=None))
    inventory = {"scope": "no-enumerated-default-root-non-target", "observed": 1, "unqualified": 1,
        "unreadable_name": 0, "added": 0, "removed": 0, "named_security_counts": {role: 0 for role in d.SECURITY_PROCESSES},
        "warning_absence_qualified": False}
    if fault == "scope":
        inventory["scope"] = "zero-hwnd-non-target"
    elif fault == "qualified":
        inventory["warning_absence_qualified"] = True
    elif fault == "extra":
        inventory["image"] = "unqualified-private"
    elif fault == "bool":
        inventory["observed"] = True
    elif fault == "unreadable":
        inventory["unreadable_name"] = 2
    value["snapshots"][0]["non_target_inventory"] = inventory
    if fault != "missing-readback":
        value["snapshots"][1]["non_target_inventory"] = dict(inventory)
    with pytest.raises(d.ObserverPrimitiveFailure) as caught:
        d.validate_window_observation(value, SOURCE)
    assert caught.value.code == "snapshot.inventory.schema"


@pytest.mark.parametrize("fault", ["disappeared", "denied", "unexpected"])
def test_non_target_name_failures_are_unqualified_or_fixed_diagnostic(monkeypatch, fault):
    import psutil
    def name():
        if fault == "disappeared":
            raise psutil.NoSuchProcess(2)
        if fault == "denied":
            raise psutil.AccessDenied(2)
        raise RuntimeError("synthetic-private-message")
    backend = SimpleNamespace(pids=lambda: [1, 2], Process=lambda pid: SimpleNamespace(name=name),
        NoSuchProcess=psutil.NoSuchProcess, AccessDenied=psutil.AccessDenied)
    monkeypatch.setattr(d.time, "monotonic", lambda: 0)
    if fault == "unexpected":
        with pytest.raises(d.ObserverPrimitiveFailure) as caught:
            d.non_target_inventory(backend, {1}, 10)
        assert caught.value.code == "snapshot.inventory.name"
        assert "synthetic-private-message" not in json.dumps(caught.value.receipt)
    else:
        value = d.non_target_inventory(backend, {1}, 10)
        assert value["unqualified"] == value["unreadable_name"] == 1

"""Causal replay of every post-probe boundary, using synthetic APIs/processes only."""

import ctypes
import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from scripts import cloud_windows_historical_diagnostic as d


class Function:
    def __init__(self, callback):
        self.callback = callback

    def __call__(self, *args):
        return self.callback(*args)


@pytest.mark.parametrize(
    "mode,code",
    [
        ("open", "desktop.open"),
        ("name-api", "desktop.name"),
        ("nondefault", "desktop.name"),
        ("close", "desktop.close"),
        (None, None),
    ],
)
def test_desktop_error_is_causal_numeric_and_never_switches(monkeypatch, mode, code):
    closed = []

    def name(handle, index, buffer, size, needed):
        needed._obj.value = 16
        buffer.value = "SECRET-Desktop" if mode == "nondefault" else "Default"
        return mode != "name-api"

    api = SimpleNamespace(
        OpenInputDesktop=Function(lambda *a: 0 if mode == "open" else 0x100000001),
        GetUserObjectInformationW=Function(name),
        CloseDesktop=Function(lambda handle: closed.append(handle) or mode != "close"),
    )
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *_, **__: api, raising=False)
    monkeypatch.setattr(
        d,
        "desktop_context",
        lambda _: {"session_id": 0, "station_is_winsta0": False, "thread_desktop_is_default": True},
    )
    monkeypatch.setattr(d, "win32_error", lambda: 5)
    checks = {}
    if code is None:
        d.default_desktop(checks)
    else:
        with pytest.raises(d.InfrastructureFailure) as caught:
            d.default_desktop(checks)
        assert caught.value.receipt["infrastructure_code"] == code
        conditions = caught.value.receipt["conditions"]
        assert conditions.get("session_id", 0) == 0
        if mode != "nondefault":
            assert conditions["win32_error"] == 5
        else:
            assert conditions["name_query_succeeded"] and not conditions["name_is_default"]
    assert bool(closed) == (mode != "open")
    assert api.OpenInputDesktop.restype is ctypes.wintypes.HANDLE
    assert "SECRET" not in json.dumps(checks)


@pytest.mark.parametrize(
    "mode,code",
    [
        ("owner", "windows.owner"),
        ("enum", "windows.enumerate"),
        ("count", "windows.count"),
        (None, None),
    ],
)
def test_window_snapshot_failure_has_api_cause(monkeypatch, mode, code):
    def owner(hwnd, pid):
        pid._obj.value = 123
        return 0 if mode == "owner" else 1

    def enumerate_windows(callback, _):
        if mode == "enum":
            return False
        for hwnd in range(1, 258 if mode == "count" else 3):
            if not callback(hwnd, 0):
                return False
        return True

    api = SimpleNamespace(
        GetWindowThreadProcessId=Function(owner),
        IsWindowVisible=Function(lambda _: True),
        EnumWindows=Function(enumerate_windows),
    )
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *_, **__: api, raising=False)
    monkeypatch.setattr(
        d.ctypes, "WINFUNCTYPE", lambda *_: lambda callback: callback, raising=False
    )
    monkeypatch.setattr(d, "win32_error", lambda: 5)
    checks = {}
    if code:
        with pytest.raises(d.InfrastructureFailure) as caught:
            d.visible_windows(checks)
        assert caught.value.receipt["infrastructure_code"] == code
    else:
        assert d.visible_windows(checks) == {1: 123, 2: 123}


@pytest.mark.parametrize(
    "mode,code",
    [
        ("gone", "window.alive"),
        ("class", "window.class"),
        ("unknown", "window.kind"),
        ("login", None),
        ("splash", None),
    ],
)
def test_owned_window_kind_is_measured_without_logging_title(monkeypatch, mode, code):
    def text(hwnd, buffer, length):
        buffer.value = "CostFlow_X" if mode == "login" else "SECRET-Title"
        return len(buffer.value)

    def classname(hwnd, buffer, length):
        buffer.value = (
            "TkTopLevel" if mode == "splash" else "QtWindow" if mode == "login" else "SECRET-Class"
        )
        return 0 if mode == "class" else len(buffer.value)

    api = SimpleNamespace(
        IsWindow=Function(lambda _: mode != "gone"),
        GetWindowTextW=Function(text),
        GetClassNameW=Function(classname),
    )
    monkeypatch.setattr(d.ctypes, "WinDLL", lambda *_, **__: api, raising=False)
    monkeypatch.setattr(d, "win32_error", lambda: 5)
    checks = {}
    if code:
        with pytest.raises(d.InfrastructureFailure) as caught:
            d.window_kind(123, checks)
        assert caught.value.receipt["infrastructure_code"] == code
    else:
        assert d.window_kind(123, checks) == (
            "login-candidate" if mode == "login" else "shipping-splash"
        )
    assert "SECRET" not in json.dumps(checks)


@pytest.mark.parametrize("command", ["inspect", "get-value", "get-property"])
@pytest.mark.parametrize(
    "error", ["stale_element", "no_interactive_desktop", "invalid_arguments", "SECRET"]
)
def test_actual_winapp_stderr_error_envelope_preserves_only_fixed_code(monkeypatch, command, error):
    monkeypatch.setattr(d.shutil, "which", lambda *_, **__: "/synthetic/winapp.exe")

    def child(args, **kwargs):
        assert args[0] == "/synthetic/winapp.exe" and kwargs["stdin"] == subprocess.DEVNULL
        kwargs["stderr"].write(
            json.dumps(
                {
                    "error": {
                        "code": error,
                        "message": "SECRET",
                        "selector": "SECRET",
                        "details": "SECRET-stack",
                    }
                }
            ).encode()
        )
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(d.subprocess, "run", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json("winapp", "ui", command, "-w", "123", "--json")
    x = caught.value.receipt
    assert x["diagnostic_code"] == ("child.exit" if error == "SECRET" else "child.uia_failed")
    assert x["child_process"]["operation"] == "ui." + command.replace("-", "_")
    assert "SECRET" not in json.dumps(x)


def test_legacy_and_velopack_loopback_routes_real_readback_without_external_fetch(tmp_path):
    package = tmp_path / "synthetic.nupkg"
    package.write_bytes(b"synthetic-package-only")
    payloads = d.loopback_payloads(package, hashlib.sha256(package.read_bytes()).hexdigest())
    server = d.loopback_server(payloads)
    checks = {}
    try:
        d.start_loopback(server)
        d.loopback_selfcheck(server, payloads, checks)
        from costflow.services.updater import check_for_update

        legacy = json.loads(payloads["/manifest.json"])
        result = check_for_update(legacy, "2.4.6")
        assert result.supported and not result.available and not result.offline_grace_expired
        assert (
            json.loads(payloads["/velopack/releases.win.json"])["Assets"][0]["SHA256"]
            == hashlib.sha256(package.read_bytes()).hexdigest().upper()
        )
    finally:
        counts = d.stop_loopback(server, checks)
    assert counts["selfcheck_manifest"] == counts["selfcheck_velopack"] == 1
    assert counts["app_manifest"] == counts["app_velopack"] == 0
    assert not server._costflow_thread.is_alive()


def test_loopback_failed_thread_start_closes_socket_without_shutdown_wait(tmp_path, monkeypatch):
    server = d.loopback_server({"/manifest.json": b"{}"})

    def fail(*_):
        raise RuntimeError("SECRET-thread")

    monkeypatch.setattr(d.threading.Thread, "start", fail)
    with pytest.raises(RuntimeError):
        d.start_loopback(server)
    monkeypatch.setattr(
        server, "shutdown", lambda: pytest.fail("Unstarted server shutdown deadlocks")
    )
    d.stop_loopback(server)
    assert server.socket.fileno() == -1


@pytest.fixture
def driver(tmp_path, monkeypatch):
    appdata = tmp_path / "appdata"
    appdata.mkdir()
    setup_file = tmp_path / "synthetic-setup.exe"
    setup_file.write_bytes(b"setup")
    full = tmp_path / "synthetic-full.nupkg"
    full.write_bytes(b"package")
    root = tmp_path / "run"
    image = root / "install/current/CostFlow.exe"
    updater = root / "install/Update.exe"
    state = SimpleNamespace(
        mode=None,
        calls=[],
        next_pid=200,
        clock=0.0,
        snapshots=0,
        setup=None,
        processes={},
        image=image,
        root=root,
        active=None,
        probe_count=0,
        child_generation=0,
        hash_reads=0,
        source_reads=0,
        close_snapshots=0,
        phase=None,
        cleanup_started=False,
    )

    class Process:
        def __init__(self, pid, path, parent=100):
            self.pid, self.path, self.parent, self.alive = pid, path, parent, True
            self.reads = 0

        @property
        def info(self):
            return {
                "pid": self.pid,
                "ppid": self.parent,
                "exe": str(self.path),
                "name": self.path.name,
                "create_time": 1000.0 + self.pid,
            }

        def ppid(self):
            return self.parent

        def exe(self):
            return str(self.path)

        def create_time(self):
            self.reads += 1
            if state.mode == "cleanup.identity" and self.pid >= 200 and state.cleanup_started:
                return 99999.0
            if (
                state.mode == "process.parent"
                and self.pid >= 200
                and state.child_generation == 99
            ):
                return 1001.0 + self.pid
            if state.mode == "baseline.capture" and self.pid == 1:
                raise psutil.AccessDenied(self.pid)
            return 1000.0 + self.pid

        def is_running(self):
            if (state.mode or "").startswith("cleanup."):
                return False
            if state.mode == "app.close_status":
                raise psutil.AccessDenied(self.pid)
            return self.alive

        def status(self):
            return psutil.STATUS_RUNNING

        def terminate(self):
            state.calls.append(("terminate", self.pid))
            self.alive = False

        def wait(self, timeout):
            if state.mode == "cleanup.terminate":
                raise psutil.TimeoutExpired(timeout)
            self.alive = False

    base = Process(1, tmp_path / "synthetic-baseline.exe", 0)
    state.processes[1] = base

    class Child:
        def __init__(self, pid):
            self.pid = pid
            self.returncode = None

        def poll(self):
            if state.mode == "cleanup.poll" and self.pid >= 200 and state.phase == "cleanup.poll":
                raise OSError(5, "SECRET")
            if self.pid == 100:
                if state.mode == "setup.poll":
                    raise PermissionError(5, "SECRET")
                if state.mode in {"setup.timeout", "guard.setup_window", "setup.identity"}:
                    return None
                self.returncode = 9 if state.mode == "setup.exit" else 0
                state.processes[self.pid].alive = False
                return self.returncode
            if state.mode == "app.launcher_exit":
                self.returncode = 9
                state.processes[self.pid].alive = False
                return 9
            if not state.processes[self.pid].alive:
                self.returncode = 0
                return 0
            return None

    def process(pid):
        if state.mode == "setup.identity" and pid == 100:
            raise psutil.AccessDenied(pid)
        if state.mode == "app.identity" and pid >= 200:
            raise psutil.AccessDenied(pid)
        p = state.processes.get(pid)
        if p is None or not p.alive:
            raise psutil.NoSuchProcess(pid)
        return p

    def process_iter(fields):
        if fields == ["name"]:
            if state.mode == "guard.scan" and state.snapshots:
                raise PermissionError(5, "SECRET")
            return (
                [SimpleNamespace(info={"name": "smartscreen.exe"})]
                if state.mode == "guard.security"
                else []
            )
        if fields == ["exe"] and (state.mode or "").startswith("cleanup."):
            return []
        if fields == ["exe"] and state.mode == "app.before_launch":
            return [SimpleNamespace(info={"exe": str(image)})]
        if fields == ["exe"] and state.mode == "app.exit_timeout" and ("property",) in state.calls:
            return [SimpleNamespace(info={"exe": str(image)})]
        if fields == ["exe"] and state.mode == "app.no_processes":
            raise psutil.AccessDenied(200)
        if fields == ["name", "exe"] and state.mode == "install.auto_scan":
            raise psutil.AccessDenied(100)
        if fields == ["pid", "ppid", "exe", "create_time"]:
            if state.mode == "guard.children":
                raise PermissionError(5, "SECRET")
            if state.active and state.mode in {
                "process.parent",
                "process.child_birth",
                "process.child_hash",
                "process.ancestry",
                "app.unique_login",
            }:
                generation = state.child_generation
                if state.mode == "process.parent":
                    state.child_generation = 99
                parent = state.active if generation == 0 else 500 + generation - 1
                pid = 500 + generation
                child = Process(pid, image, parent)
                if state.mode == "process.child_birth":
                    child = SimpleNamespace(
                        pid=pid,
                        info={"pid": pid, "ppid": parent, "exe": str(image), "create_time": 0.0},
                    )
                state.processes[pid] = child
                if state.mode == "process.ancestry":
                    state.child_generation += 1
                return [child]
            return []
        return [p for pid, p in state.processes.items() if pid != 1 and p.alive]

    def popen(args, **kwargs):
        assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        stage = "setup.start" if Path(args[0]) == setup_file else "app.start"
        state.calls.append((stage,))
        if state.mode == stage:
            raise PermissionError(5, "SECRET", "/SECRET")
        pid = 100 if stage == "setup.start" else state.next_pid
        if pid != 100 and state.mode != "app.distinct_cold":
            state.next_pid += 1
        state.processes[pid] = Process(pid, setup_file if pid == 100 else image, 1)
        if pid != 100:
            state.active = pid
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(b"image")
        updater.parent.mkdir(parents=True, exist_ok=True)
        updater.write_bytes(b"updater")
        version = "2.4.5" if state.mode == "install.version" else "2.4.6"
        (image.parent / "sq.version").write_text(
            "<package><version>" + version + "</version></package>"
        )
        return Child(pid)

    def windows(checks):
        state.snapshots += 1
        result = {10: 1}
        if state.mode == "guard.windows" and state.snapshots > 1:
            raise PermissionError(5, "SECRET")
        if state.snapshots > 1 and state.mode == "guard.baseline":
            result = {10: 2}
        if state.snapshots > 1 and state.mode == "guard.new_owner":
            result[999] = 999
        if state.mode == "guard.setup_window" and 100 in state.processes:
            result[1000] = 100
        if state.mode == "app.close_owner" and ("property",) in state.calls:
            state.close_snapshots += 1
            if state.close_snapshots == 2:
                return result
        if state.active and state.processes[state.active].alive:
            result[10000 + state.active] = state.active
            if state.mode == "app.unique_login":
                result[10500] = 500
            if state.mode == "guard.login_hwnd" and ("property",) in state.calls:
                result[20000 + state.active] = state.active
        return result

    state.processes[2] = Process(2, base.path, 0)
    element = {
        "type": "Edit",
        "selector": "txt-synthetic",
        "isOffscreen": False,
        "isEnabled": True,
        "width": 120,
        "height": 32,
    }

    def run_json(*args, **kwargs):
        if kwargs.get("role") == "probe":
            state.probe_count += 1
            if state.mode in {"dpapi.seed", "dpapi.read"} and state.probe_count == (
                1 if state.mode == "dpapi.seed" else 2
            ):
                raise d.HistoricalChildFailure(
                    "child.timeout", {"timed_out": True, "exit_code": None}
                )
            if state.mode == "app.profile" and state.probe_count > 2:
                raise d.HistoricalChildFailure(
                    "child.probe_failed", {"probe_phase": "cache_unprotect", "exit_code": 1}
                )
            return {
                "pid": 3001 if state.mode == "dpapi.distinct" else 3000 + state.probe_count,
                "dpapi_default_protector": state.mode != "dpapi.receipt",
                "settings_preserved": True,
                "cache_canonical_hash": "a" * 64,
            }
        assert args[:2] == ("winapp", "ui") and args[-1] == "--json"
        if "timeout" in kwargs:
            assert 1 <= kwargs["timeout"] <= 30
        command = args[2]
        if (
            state.mode
            == "app."
            + {"inspect": "inspect", "get-value": "value", "get-property": "property"}[command]
        ):
            raise d.HistoricalChildFailure(
                "child.uia_failed",
                {
                    "operation": "ui." + command.replace("-", "_"),
                    "uia_error_code": "stale_element",
                    "exit_code": 1,
                },
            )
        if command == "inspect":
            elements = [dict(element)]
            if state.mode == "uia.unique":
                elements *= 2
            if state.mode == "uia.selector":
                elements[0]["selector"] = ""
            if state.mode == "uia.tree_element":
                elements = [None]
            if state.mode == "app.value_budget":
                elements *= 65
            return {
                "windows": [
                    {
                        "hwnd": 999
                        if state.mode == "app.hwnd"
                        else int(args[args.index("-w") + 1]),
                        "elements": elements,
                    }
                ]
            }
        if command == "get-value":
            return {
                "elementId": "wrong" if state.mode == "app.value_binding" else args[3],
                "text": "not-ready" if state.mode == "app.login_timeout" else d.acceptance.USERNAME,
            }
        state.calls.append(("property",))
        actual = dict(element)
        if state.mode == "app.visible_property":
            actual["isOffscreen"] = True
        return {
            "elementId": "wrong" if state.mode == "app.property_binding" else args[3],
            "element": actual,
        }

    def close(hwnd, *_):
        if state.mode == "app.close_message":
            return False
        if state.mode != "app.close_timeout" and not (state.mode or "").startswith("cleanup."):
            state.processes[state.active].alive = False
        return True

    def bound(path, *_):
        code = (
            "install.updater"
            if path.name == "Update.exe"
            else "install.image"
            if path.name == "CostFlow.exe"
            else "setup.hash"
        )
        if state.mode == code:
            raise RuntimeError("SECRET-hash")
        if path == image:
            state.hash_reads += 1
            if state.mode in {"app.hash_before", "process.child_hash", "app.hash_after"} and state.phase == state.mode:
                raise RuntimeError("SECRET-hash")

    def desktop(checks):
        state.calls.append(("guard",))
        if state.mode == "desktop.open":
            d.require_infrastructure(checks, "desktop.open", False, win32_error=5, session_id=0)

    monkeypatch.setattr(
        d,
        "os",
        SimpleNamespace(
            name="nt",
            getpid=lambda: 1,
            environ={
                "APPDATA": str(appdata),
                "GITHUB_ACTIONS": "true",
                "RUNNER_OS": "Windows",
                "GITHUB_RUN_ATTEMPT": "1",
            },
        ),
    )
    original_check = d.infrastructure_check
    def phased_check(checks, code, action, **conditions):
        previous = state.phase
        state.phase = code
        if code == "cleanup.poll":
            state.cleanup_started = True
        try:
            return original_check(checks, code, action, **conditions)
        finally:
            state.phase = previous
    monkeypatch.setattr(d, "infrastructure_check", phased_check)
    monkeypatch.setattr(d, "python_ownership", lambda: {})
    monkeypatch.setattr(d, "hold_owned_handle", lambda pid, path, launcher: {"api": None, "handle": pid,
        "identity": {"pid": pid, "path": path, "creation": 1000 + pid}})
    monkeypatch.setattr(d, "read_owned_handle", lambda api, handle: {"pid": handle,
        "path": state.processes[handle].path, "creation": 1000 + handle})
    monkeypatch.setattr(d, "close_owned_handle", lambda binding: None)

    def source_read(**_):
        state.source_reads += 1
        if state.mode == "source.after" and state.source_reads > 1:
            raise RuntimeError("SECRET-source")

    monkeypatch.setattr(d.cloud_dev, "check_source", source_read)
    monkeypatch.setattr(d, "verify_public_provenance", lambda *_, **__: None)
    monkeypatch.setattr(d, "default_desktop", desktop)
    monkeypatch.setattr(d, "visible_windows", windows)
    monkeypatch.setattr(d, "local_process_session", lambda _: 2)
    monkeypatch.setattr(d, "desktop_context", lambda _=None: {"session_query_succeeded": True,
        "session_id": 2, "station_available": True, "station_is_winsta0": True,
        "thread_desktop_available": True, "thread_desktop_is_default": True})

    def observation(checks, source):
        native = windows(checks)
        d.infrastructure_check(checks, "guard.scan", lambda: list(process_iter(["name"])))
        rows = {str(hwnd): {"hwnd": hwnd, "tid": 1, "pid": pid, "visible": hwnd != 10,
                           "owner_hwnd": 0, "class_sha256": "d" * 64} for hwnd, pid in native.items()}
        processes = {}
        for pid in set(native.values()):
            p = state.processes.get(pid)
            processes[str(pid)] = {"pid": pid, "created": p.create_time() if p else 1000.0 + pid,
                "path": str(p.path if p else tmp_path / "unknown.exe"), "sha256": "a" * 64, "session_id": 2}
        if state.mode == "guard.process":
            for pid, value in processes.items():
                if int(pid) >= 200:
                    value["created"] += 1
        security = {role: [] for role in d.SECURITY_PROCESSES}
        if state.mode in {"guard.security", "background_security"}:
            security["smartscreen.exe"] = [999]
            if state.mode == "guard.security":
                rows["999"] = {"hwnd": 999, "tid": 1, "pid": 999, "visible": True,
                               "owner_hwnd": 0, "class_sha256": "d" * 64}
            processes["999"] = {"pid": 999, "created": 1999.0, "path": str(tmp_path / "smartscreen.exe"),
                                "sha256": "b" * 64, "session_id": 2}
        if state.mode == "baseline_shell_prompt":
            rows["10"]["visible"] = True
        return {"session_id": 2, "desktop": "WinSta0/Default", "active": True,
                "windows": rows, "processes": processes, "security": security,
                "passive": {"windows": {key: {"uia": {"root_only": True, "property_errors": {},
                    "pid": w["pid"], "native_hwnd": w["hwnd"], "window_pattern": True,
                    "is_modal": False, "is_dialog": False}} for key, w in rows.items() if w["visible"]}}}

    monkeypatch.setattr(d, "observe_windows", observation)
    monkeypatch.setattr(d, "window_kind", lambda *_, **__: "login-candidate")
    monkeypatch.setattr(d, "run_json", run_json)
    monkeypatch.setattr(d.signatures, "_bound_file", bound)
    monkeypatch.setattr(d.subprocess, "Popen", popen)
    monkeypatch.setattr(psutil, "Process", process)
    monkeypatch.setattr(psutil, "process_iter", process_iter)

    def dll(*_, **__):
        if state.mode == "app.close_api":
            raise OSError(5, "SECRET")
        return SimpleNamespace(PostMessageW=Function(close))

    monkeypatch.setattr(
        d.ctypes,
        "WinDLL",
        dll,
        raising=False,
    )
    monkeypatch.setattr(d, "win32_error", lambda: 5)

    def clock():
        state.clock += 0.01 if state.mode == "app.value_budget" else 2.0
        return state.clock

    monkeypatch.setattr(d.time, "monotonic", clock)
    monkeypatch.setattr(d.time, "sleep", lambda _: None)
    fake_server = SimpleNamespace(
        server_address=("127.0.0.1", 1),
        server_port=1,
        _costflow_http_errors=0,
        _costflow_thread=None,
        _costflow_requests={},
        _costflow_serve_failure=None,
    )
    monkeypatch.setattr(d, "loopback_server", lambda _: fake_server)
    monkeypatch.setattr(
        d,
        "start_loopback",
        lambda server: setattr(server, "_costflow_thread", SimpleNamespace(is_alive=lambda: True)),
    )
    monkeypatch.setattr(d, "loopback_selfcheck", lambda *a: None)
    monkeypatch.setattr(d, "stop_loopback", lambda *a: {})
    context = {
        "freeze": {
            "source": {"commit": "1" * 40, "tree": "2" * 40},
            "assets": {"full": {"sha256": "a" * 64}},
        },
        "freeze_sha256": "a" * 64,
        "files": {"setup": setup_file, "full": full},
        "proof": {
            "files": {
                "setup": {"bytes": 5, "sha256": "a" * 64},
                "image": {"bytes": 5, "sha256": "a" * 64},
                "updater": {"bytes": 7, "sha256": "a" * 64},
            }
        },
    }
    state.execute = lambda: d.execute(context, str(root), d.CONFIRM)
    return state


def test_complete_synthetic_driver_retains_two_cold_witnesses_and_guards_before_launch(driver):
    result = driver.execute()
    assert result["passed"], result["failure"]
    assert all(w["completed"] and w["profile"] for w in result["steps"]["two_cold_native_launches"])
    assert result["steps"]["ordinary_setup_install"]["completed"]
    for index, call in enumerate(driver.calls):
        if call[0] in {"setup.start", "app.start"}:
            assert driver.calls[index - 1] == ("guard",)
    starts = result["startup_attempts"]
    assert len(starts) == 3 and all(s["method"] == "subprocess.Popen" and s["shell"] is False and s["started"] for s in starts)
    assert starts[0]["window_scope"] == "silent-install" and starts[0]["argv"][1:3] == ["--silent", "--installto"]
    assert all(s["window_scope"] == "login-visibility" and len(s["argv"]) == 1 for s in starts[1:])
    assert not result["interactive_flow_qualified"]


def test_synthetic_full_driver_accepts_stable_background_process_telemetry_without_security_action(driver):
    driver.mode = "background_security"
    result = driver.execute()
    assert result["passed"], result["failure"]
    assert result["infrastructure_checks"]["guard.security"]["conditions"]["smartscreen_count"] == 1
    assert not any(c[0] == "terminate" for c in driver.calls)
    assert all(not value for key, value in result.items() if key.endswith("_qualified"))


def test_existing_shell_hosted_baseline_prompt_is_blocked_before_setup(driver):
    driver.mode = "baseline_shell_prompt"
    result = driver.execute()
    assert result["failure"]["infrastructure_code"] == "guard.new_owner"
    assert result["failure"]["step"] == "desktop_preparation"
    assert result["startup_attempts"] == [] and not result["packaged_code_executed"]


@pytest.mark.parametrize(
    "mode",
    [
        "app.close_owner",
        "app.hwnd",
        "app.unique_login",
        "app.distinct_cold",
        "baseline.capture",
        "guard.children",
        "guard.windows",
        "setup.poll",
        "install.auto_scan",
        "process.parent",
        "process.child_birth",
        "process.child_hash",
        "process.ancestry",
        "app.identity",
        "app.close_api",
        "app.close_status",
        "app.no_processes",
        "app.exit_timeout",
        "app.hash_before",
        "app.hash_after",
        "source.after",
        "dpapi.seed",
        "dpapi.read",
        "dpapi.receipt",
        "dpapi.distinct",
        "desktop.open",
        "guard.scan",
        "guard.security",
        "guard.baseline",
        "guard.new_owner",
        "guard.process",
        "guard.setup_window",
        "guard.login_hwnd",
        "setup.hash",
        "setup.start",
        "setup.identity",
        "setup.timeout",
        "setup.exit",
        "install.image",
        "install.updater",
        "install.version",
        "app.before_launch",
        "app.start",
        "app.launcher_exit",
        "app.inspect",
        "app.value",
        "uia.unique",
        "uia.selector",
        "uia.tree_element",
        "app.value_budget",
        "app.value_binding",
        "app.property",
        "app.property_binding",
        "app.visible_property",
        "app.profile",
        "app.close_message",
        "app.close_timeout",
        "app.login_timeout",
    ],
)
def test_real_remaining_driver_failure_branches_have_causal_receipts(driver, mode):
    driver.mode = mode
    result = driver.execute()
    assert not result["passed"], mode
    assert result["failure"]["infrastructure_code"] == mode, result["failure"]
    assert "SECRET" not in json.dumps(result)
    assert all(not v for k, v in result.items() if k.endswith("_qualified"))
    assert json.loads((driver.root / "evidence/receipt.json").read_text()) == result
    if mode == "setup.identity":
        assert result["packaged_code_executed"] and result["cleanup_complete"] is False
        assert (
            result["infrastructure_checks"]["cleanup.untracked"]["conditions"]["ownership_verified"]
            is False
        )
        assert not any(c[0] == "terminate" for c in driver.calls)
    if mode in {"app.close_message", "app.close_timeout"}:
        assert result["steps"]["two_cold_native_launches"][0]["profile"]
        assert not result["steps"]["two_cold_native_launches"][0]["completed"]
    if mode == "setup.exit":
        assert result["failure"]["conditions"]["exit_code"] == 9


@pytest.mark.parametrize("exit_code", [0, 1])
def test_stderr_error_with_valid_stdout_always_fails_closed(monkeypatch, exit_code):
    monkeypatch.setattr(d.shutil, "which", lambda *_, **__: "/synthetic/winapp.exe")

    def child(args, **kwargs):
        kwargs["stderr"].write(b'{"error":{"code":"stale_element","message":"SECRET"}}')
        kwargs["stdout"].write(b'{"elementId":"synthetic","text":"synthetic"}')
        return SimpleNamespace(returncode=exit_code)

    monkeypatch.setattr(d.subprocess, "run", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json("winapp", "ui", "get-value", "synthetic", "--json")
    assert caught.value.receipt["diagnostic_code"] == "child.uia_failed"
    assert caught.value.receipt["child_process"]["exit_code"] == exit_code
    assert "SECRET" not in json.dumps(caught.value.receipt)


@pytest.mark.parametrize(
    "mode,code",
    [
        ("mapping", "uia.tree_windows"),
        ("count", "uia.tree_windows"),
        ("hwnd", "uia.tree_hwnd"),
        ("dpi", "uia.tree_hwnd"),
        ("depth", "uia.tree_depth"),
        ("children", "uia.tree_depth"),
        ("element_count", "uia.tree_element"),
    ],
)
def test_uia_shape_limits_fail_with_bounded_conditions(mode, code):
    tree = {"windows": [{"hwnd": 123, "elements": []}]}
    if mode == "mapping":
        tree = []
    elif mode == "count":
        tree["windows"] *= 17
    elif mode == "hwnd":
        tree["windows"][0]["hwnd"] = True
    elif mode == "dpi":
        tree["windows"][0]["dpiError"] = "SECRET"
    elif mode == "children":
        tree["windows"][0]["elements"] = [{"children": {}}]
    elif mode == "element_count":
        tree["windows"][0]["elements"] = [{}] * 4097
    else:
        elements = []
        for _ in range(34):
            elements = [{"children": elements}]
        tree["windows"][0]["elements"] = elements
    checks = {}
    with pytest.raises(d.InfrastructureFailure) as caught:
        list(d.tree_elements(tree, checks))
    assert caught.value.receipt["infrastructure_code"] == code
    assert "SECRET" not in json.dumps(checks)


@pytest.mark.parametrize("mode", ["serve", "shutdown", "dead", "http", "shutdown_wait"])
def test_loopback_thread_faults_and_liveness_are_sanitized(monkeypatch, mode):
    class Thread:
        def __init__(self, target=None, daemon=None):
            self.target = target
            self.alive = False

        def start(self):
            if mode == "shutdown_wait":
                self.alive = True
                return
            if self.target:
                self.target()

        def is_alive(self):
            return self.alive

        def join(self, timeout):
            assert timeout == 2

    def fail(*_, **__):
        raise OSError(5, "SECRET-raw-thread")

    serving = Thread()
    serving.alive = mode not in {"serve", "dead"}
    server = SimpleNamespace(
        _costflow_thread=serving,
        _costflow_serve_failure=None,
        _costflow_shutdown_failure=None,
        _costflow_http_errors=1 if mode == "http" else 0,
        _costflow_requests={},
        serve_forever=fail,
        shutdown=fail,
        server_close=lambda: None,
    )
    monkeypatch.setattr(d.threading, "Thread", Thread)
    checks = {}
    if mode == "serve":
        d.start_loopback(server)
    with pytest.raises(d.InfrastructureFailure) as caught:
        if mode in {"serve", "dead", "http"}:
            d.loopback_health(server, checks)
        else:
            d.stop_loopback(server, checks)
    receipt = caught.value.receipt
    assert receipt["infrastructure_code"] == (
        "loopback.shutdown_wait"
        if mode == "shutdown_wait"
        else "loopback.shutdown"
        if mode == "shutdown"
        else "loopback.health"
    )
    if mode in {"serve", "shutdown"}:
        assert receipt["exception_kind"] == "OSError" and receipt["os_error"] == 5
    assert "SECRET" not in json.dumps(receipt)


@pytest.mark.parametrize("mode", ["wrong", "oversized", "symlink", "invalid_xml"])
def test_installed_version_is_bounded_and_fixed_before_assertion(tmp_path, mode):
    path = tmp_path / "sq.version"
    path.write_text(
        "<package><version>2.4.5</version></package>"
        if mode == "wrong"
        else "x" * 65537
        if mode == "oversized"
        else "<invalid"
    )
    if mode == "symlink":
        actual = tmp_path / "actual"
        actual.write_text("<package><version>2.4.6</version></package>")
        path.unlink()
        path.symlink_to(actual)
    checks = {}
    with pytest.raises(d.InfrastructureFailure) as caught:
        d.infrastructure_check(checks, "install.version", lambda: d.installed_version(path, checks))
    assert caught.value.receipt["infrastructure_code"] == "install.version"
    assert checks["install.version"]["state"] == "failed"


@pytest.mark.parametrize(
    "mode,code",
    [
        ("cleanup.identity", "cleanup.identity"),
        ("cleanup.poll", "cleanup.poll"),
        ("cleanup.terminate", "cleanup.leftover"),
        ("cleanup.leftover", "cleanup.leftover"),
    ],
)
def test_cleanup_debt_never_qualifies_and_unproved_process_is_not_killed(driver, mode, code):
    driver.mode = mode
    result = driver.execute()
    assert not result["passed"]
    assert result["failure"]["infrastructure_code"] == code, result["failure"]
    assert result.get("forced_cleanup", False) is (mode not in {"cleanup.identity"})
    if mode == "cleanup.identity":
        assert not any(c[0] == "terminate" for c in driver.calls)
    if mode in {"cleanup.identity", "cleanup.poll", "cleanup.terminate"}:
        assert result["cleanup_complete"] is False
    assert "SECRET" not in json.dumps(result)


@pytest.mark.parametrize("operation", ["payload", "bind", "start", "selfcheck", "shutdown"])
def test_loopback_preparation_and_cleanup_api_faults_have_distinct_phase(
    driver, monkeypatch, operation
):
    def fail(*_, **__):
        raise OSError(5, "SECRET-network-or-thread")

    name = {
        "payload": "loopback_payloads",
        "bind": "loopback_server",
        "start": "start_loopback",
        "selfcheck": "loopback_selfcheck",
        "shutdown": "stop_loopback",
    }[operation]
    monkeypatch.setattr(d, name, fail)
    result = driver.execute()
    assert result["failure"]["infrastructure_code"] == "loopback." + operation
    assert result["failure"]["os_error"] == 5
    assert not result["passed"] and "SECRET" not in json.dumps(result)
    if operation != "shutdown":
        assert not result["packaged_code_executed"]


@pytest.mark.parametrize(
    "function,code",
    [
        ("default_desktop", "desktop.api"),
        ("visible_windows", "windows.api"),
        ("window_kind", "window.api"),
    ],
)
def test_win32_loader_failures_have_fixed_codes(monkeypatch, function, code):
    def fail(*_, **__):
        raise OSError(5, "SECRET-loader")

    monkeypatch.setattr(d.ctypes, "WinDLL", fail, raising=False)
    checks = {}
    with pytest.raises(d.InfrastructureFailure) as caught:
        getattr(d, function)(123, checks) if function == "window_kind" else getattr(d, function)(
            checks
        )
    assert caught.value.receipt["infrastructure_code"] == code
    assert caught.value.receipt["os_error"] == 5 and "SECRET" not in json.dumps(checks)


def test_owner_receipt_write_failure_is_causal_and_precedes_packaged_execution(driver, monkeypatch):
    original = Path.write_text

    def write(path, *args, **kwargs):
        if path.name == "profile-ownership.json":
            raise OSError(5, "SECRET")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write)
    result = driver.execute()
    assert result["failure"]["infrastructure_code"] == "controller.ownership"
    assert not result["packaged_code_executed"]


def test_missing_winapp_executable_fails_before_any_subprocess(monkeypatch):
    monkeypatch.setattr(d.shutil, "which", lambda *_, **__: None)
    monkeypatch.setattr(d.subprocess, "run", lambda *_, **__: pytest.fail("No child may start"))
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json("winapp", "ui", "inspect", "-w", "123", "--json")
    assert caught.value.receipt["diagnostic_code"] == "child.start_failed"
    assert caught.value.receipt["child_process"]["available"] is False


@pytest.mark.parametrize("mode", ["process.track", "app.birth"])
def test_launch_identity_and_witness_birth_faults_are_not_generic(driver, monkeypatch, mode):
    original = d.subprocess.Popen

    def launch(args, **kwargs):
        child = original(args, **kwargs)
        if child.pid >= 200:
            process = driver.processes[child.pid]
            if mode == "process.track":
                process.path = Path("/synthetic-unrelated.exe")
            else:
                birth = process.create_time

                def read():
                    value = birth()
                    if driver.phase == "app.birth":
                        raise psutil.AccessDenied(process.pid)
                    return value

                process.create_time = read
        return child

    monkeypatch.setattr(d.subprocess, "Popen", launch)
    result = driver.execute()
    assert result["failure"]["infrastructure_code"] == mode, result["failure"]
    assert not result["passed"]


@pytest.mark.parametrize("exit_code", [0, 1])
def test_stdout_error_envelope_preserves_fixed_uia_code(monkeypatch, exit_code):
    monkeypatch.setattr(d.shutil, "which", lambda *_, **__: "/synthetic/winapp.exe")

    def child(args, **kwargs):
        kwargs["stdout"].write(b'{"error":{"code":"element_not_found","message":"SECRET"}}')
        return SimpleNamespace(returncode=exit_code)

    monkeypatch.setattr(d.subprocess, "run", child)
    with pytest.raises(d.HistoricalChildFailure) as caught:
        d.run_json("winapp", "ui", "get-value", "synthetic", "--json")
    assert caught.value.receipt["diagnostic_code"] == "child.uia_failed"
    assert caught.value.receipt["child_process"]["uia_error_code"] == "element_not_found"
    assert "SECRET" not in json.dumps(caught.value.receipt)


def test_late_serve_failure_invalidates_cleanup_even_after_worker_exits():
    thread = SimpleNamespace(is_alive=lambda: False, join=lambda timeout: None)
    server = SimpleNamespace(
        _costflow_thread=thread,
        _costflow_requests={},
        server_close=lambda: None,
        _costflow_serve_failure=d.InfrastructureFailure(
            "loopback.health", {}, OSError(5, "SECRET")
        ).receipt,
    )
    with pytest.raises(d.InfrastructureFailure) as caught:
        d.stop_loopback(server, {})
    assert caught.value.receipt["infrastructure_code"] == "loopback.health"
    assert caught.value.receipt["os_error"] == 5
    assert "SECRET" not in json.dumps(caught.value.receipt)


def test_uia_selection_only_retries_lookup_readiness_and_other_errors_are_causal(
    driver, monkeypatch
):
    def fail(*_, **__):
        raise ValueError("SECRET-schema")

    monkeypatch.setattr(d, "select_username", fail)
    result = driver.execute()
    assert result["failure"]["infrastructure_code"] == "app.select"
    assert result["failure"]["exception_kind"] == "ValueError"
    assert not result["passed"] and "SECRET" not in json.dumps(result)

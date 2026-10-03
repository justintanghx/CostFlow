"""Synthetic installer checks; never run account tools, Docker or production."""

import ast
import builtins
import hashlib
import json
import stat
import subprocess
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from scripts import ops_host_inventory_install as installer


@pytest.fixture(autouse=True)
def no_identity_changes(monkeypatch):
    monkeypatch.setattr(installer.os, "fchown", lambda *_: None)


def state():
    return dict(files={}, dirs=[], group_created=False, user_created=False,
                group_attempted=False, user_attempted=False, uncertain_mutation=False, uid=None, gid=None,
                created_uid=None, created_gid=None)


def targets(monkeypatch, tmp_path):
    root, config = tmp_path / "libexec", tmp_path / "config"
    for key, path in {
        "ROOT": root, "CONFIG": config, "HELPER": root / "host-inventory.py",
        "HELPER_PENDING": root / ".host-inventory.py.pending",
        "APPROVAL": config / "approval.json", "APPROVAL_PENDING": config / ".approval.json.pending",
    }.items():
        monkeypatch.setattr(installer, key, path)


@pytest.mark.parametrize("code", ["binary_drift", "target_collision", "insufficient_space",
                                 "untrusted_python_module", "loader_review_required",
                                 "sealed_launch_required", "account_collision"])
def test_failed_preflight_never_calls_mutation(monkeypatch, capsys, code):
    monkeypatch.setattr(installer, "preflight", lambda: installer.fail(code))
    monkeypatch.setattr(installer, "install", lambda *_: pytest.fail("mutation before preflight"))
    monkeypatch.setattr(installer, "rollback", lambda *_: pytest.fail("nothing created"))
    assert installer.main() == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "blocked" and receipt["error"] == code
    assert receipt["local_preflight_passed"] is False
    assert receipt["tat_created"] is receipt["grants_changed"] is False


def test_repository_copy_cannot_install():
    assert installer.entry_error() == "sealed_launch_required"
    assert installer.REPORT_SOURCE == b""


def test_partial_write_tracks_only_written_bytes(monkeypatch, tmp_path):
    s, path = state(), tmp_path / "new"
    original_write, calls = installer.os.write, []

    def partial(fd, data):
        calls.append(True)
        if len(calls) == 1:
            return original_write(fd, data[:3])
        raise OSError("private error never returned")

    monkeypatch.setattr(installer.os, "write", partial)
    with pytest.raises(OSError):
        installer.write_new(path, b"abcdef", 0o600, s)
    assert path.read_bytes() == b"abc"
    assert s["files"][path][2] == hashlib.sha256(b"abc").hexdigest()
    # Match our actual workspace ownership; no account/identity changes.
    if installer.os.getuid() == installer.os.getgid() == 0:
        installer.remove_owned(path, s["files"][path])
        assert not path.exists()


def test_promotion_does_not_replace_existing_file(tmp_path):
    s, source, target = state(), tmp_path / "pending", tmp_path / "existing"
    installer.write_new(source, b"candidate", 0o600, s)
    target.write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        installer.promote(source, target, s)
    assert target.read_bytes() == b"preserve" and source.read_bytes() == b"candidate"
    assert target not in s["files"]


def test_rollback_refuses_changed_file(tmp_path):
    s, path = state(), tmp_path / "new"
    installer.write_new(path, b"original", 0o600, s)
    path.write_bytes(b"changed")
    with pytest.raises(installer.InstallError, match="rollback_drift"):
        installer.remove_owned(path, s["files"][path])
    assert path.read_bytes() == b"changed"


def test_rollback_cannot_claim_interrupted_account_tool_complete():
    s = state()
    s["group_attempted"] = True
    assert installer.rollback(s, {}) is False


def account(monkeypatch, gid=201, supplementary=None):
    monkeypatch.setattr(installer.grp, "getgrnam", lambda _: SimpleNamespace(gr_gid=gid, gr_mem=[]))
    monkeypatch.setattr(installer.pwd, "getpwnam", lambda _: SimpleNamespace(
        pw_uid=200, pw_gid=gid, pw_dir="/nonexistent", pw_shell="/usr/sbin/nologin"))
    monkeypatch.setattr(installer.os, "getgrouplist", lambda *_: supplementary or [gid])


def test_socket_gid_rejected_before_user_or_files(monkeypatch):
    account(monkeypatch, gid=999)
    calls = []
    monkeypatch.setattr(installer, "command", lambda argv, _: calls.append(argv))
    monkeypatch.setattr(installer, "directory", lambda *_: pytest.fail("no directories"))
    with pytest.raises(installer.InstallError, match="account_readback_failed"):
        installer.install({}, state())
    assert calls == [("/usr/sbin/groupadd", "--system", "costflow-report")]


def test_extra_group_rejected(monkeypatch):
    account(monkeypatch, supplementary=[201, 999])
    with pytest.raises(installer.InstallError, match="account_readback_failed"):
        installer.checked_account(state())


def test_approval_stays_disabled_until_verified_then_one_report(monkeypatch, tmp_path):
    targets(monkeypatch, tmp_path)
    account(monkeypatch)
    calls, approvals = [], []
    monkeypatch.setattr(installer, "command", lambda argv, _: calls.append(argv))
    monkeypatch.setattr(installer, "trusted", lambda *_: None)
    original_hash = installer.file_hash
    monkeypatch.setattr(installer, "file_hash", lambda path: installer.PINS.get(str(path)) or original_hash(path))
    monkeypatch.setattr(installer, "REPORT_SOURCE", b"synthetic unchanged report bytes")
    original_write = installer.write_new

    def write(path, data, mode, s):
        if path == installer.APPROVAL_PENDING:
            approvals.append(json.loads(data))
        original_write(path, data, mode, s)

    monkeypatch.setattr(installer, "write_new", write)
    # The workspace test user need not be root; check matching inode/content here.
    monkeypatch.setattr(installer.os, "fchown", lambda *_: None)
    monkeypatch.setattr(installer, "owned_file", lambda path, item: (
        pytest.fail("file changed") if original_hash(path) != item[2] else None))
    report = dict(schema="costflow.read_only_host_inventory.v2", status="observed",
                  routine_sha256=installer.HELPER_HASH, instance_id=installer.INSTANCE,
                  observed_at="2026-10-03T00:00:00Z", host={}, containers=[], recovery_metadata={})

    def run(argv, seconds, output):
        calls.append(tuple(argv))
        assert seconds == 50 and output is True
        assert json.loads(installer.APPROVAL.read_bytes())["enabled"] is True
        assert installer.HELPER.read_bytes() == installer.REPORT_SOURCE
        return json.dumps(report).encode()

    monkeypatch.setattr(installer, "run", run)
    s = state()
    assert installer.install({"create_libexec": False}, s) == report
    assert [a["enabled"] for a in approvals] == [False, True]
    assert all((a["report_uid"], a["report_gid"]) == (200, 201) for a in approvals)
    assert "--no-log-init" in calls[1] and "CREATE_MAIL_SPOOL=no" in calls[1]
    assert calls[-1] == installer.REPORT_ARGV and len(calls) == 3
    assert set(s["files"]) == {installer.HELPER, installer.APPROVAL}
    assert not installer.HELPER_PENDING.exists() and not installer.APPROVAL_PENDING.exists()


def test_rollback_empty_dirs_only_preserves_unowned_contents(tmp_path):
    s, path = state(), tmp_path / "new-dir"
    installer.directory(path, 0o755, s)
    (path / "unowned").write_text("preserve")
    assert installer.rollback(s, {}) is False
    assert (path / "unowned").read_text() == "preserve"


def test_binary_drift_prevents_account_tool(monkeypatch):
    monkeypatch.setattr(installer, "trusted", lambda *_: None)
    monkeypatch.setattr(installer, "file_hash", lambda *_: "changed")
    monkeypatch.setattr(installer, "run", lambda *_: pytest.fail("must not run"))
    with pytest.raises(installer.InstallError, match="tool_drift"):
        installer.command(("/usr/sbin/groupadd", "--system", installer.NAME),
                          {"hashes": {"/usr/sbin/groupadd": "approved"}})


def fake_host(monkeypatch):
    monkeypatch.setattr(installer, "__file__", "/proc/self/fd/3")
    monkeypatch.setattr(installer, "entry_error", lambda: None)
    monkeypatch.setattr(installer, "fcntl", SimpleNamespace(
        F_SEAL_WRITE=8, F_SEAL_GROW=4, F_SEAL_SHRINK=2, F_SEAL_SEAL=1,
        F_GET_SEALS=1034, fcntl=lambda *_: 15))
    monkeypatch.setattr(installer, "REPORT_SOURCE", b"x" * 21788)
    monkeypatch.setattr(installer, "HELPER_HASH", hashlib.sha256(installer.REPORT_SOURCE).hexdigest())
    monkeypatch.setattr(installer, "runtime_trusted", lambda: None)
    monkeypatch.setattr(installer, "trusted", lambda *_: SimpleNamespace(st_mode=stat.S_IFREG | 0o755))
    monkeypatch.setattr(installer, "file_hash", lambda path: installer.PINS.get(str(path), "tools"))
    class FakePath(PurePosixPath):
        def read_text(self):
            return 'ID=ubuntu\nVERSION_ID="22.04"\n' if str(self) == "/usr/lib/os-release" else "systemd\n"

        def stat(self):
            return SimpleNamespace(st_size=100)

    monkeypatch.setattr(installer, "Path", FakePath)
    monkeypatch.setattr(installer, "os", SimpleNamespace(
        stat=lambda *_: SimpleNamespace(st_ino=42),
        statvfs=lambda *_: SimpleNamespace(f_bavail=10000, f_frsize=4096)))
    monkeypatch.setattr(installer, "absent", lambda *_: True)
    monkeypatch.setattr(installer, "account_absent", lambda: None)


@pytest.mark.parametrize("failure,code", [(None, None), ("binary", "binary_drift"),
    ("executable", "tool_not_executable"), ("space", "insufficient_space"),
    ("target", "target_collision"), ("ubuntu", "ubuntu_2204_required"),
    ("seal", "sealed_launch_required"), ("source", "report_source_mismatch")])
def test_actual_preflight_on_fake_host(monkeypatch, failure, code):
    fake_host(monkeypatch)
    if failure == "binary":
        monkeypatch.setattr(installer, "file_hash", lambda *_: "drift")
    elif failure == "executable":
        monkeypatch.setattr(installer, "trusted", lambda *_: SimpleNamespace(st_mode=stat.S_IFREG | 0o644))
    elif failure == "space":
        monkeypatch.setattr(installer.os, "statvfs", lambda *_: SimpleNamespace(f_bavail=1, f_frsize=4096))
    elif failure == "target":
        monkeypatch.setattr(installer, "absent", lambda path: path != installer.ROOT)
    elif failure == "ubuntu":
        monkeypatch.setattr(installer.Path, "read_text", lambda _: 'ID=ubuntu\nVERSION_ID="24.04"\n')
    elif failure == "seal":
        monkeypatch.setattr(installer.fcntl, "fcntl", lambda *_: 0)
    elif failure == "source":
        monkeypatch.setattr(installer, "REPORT_SOURCE", b"changed")
    if code:
        with pytest.raises(installer.InstallError, match=code):
            installer.preflight()
    else:
        result = installer.preflight()
        assert result["create_libexec"] is True
        assert result["hashes"]["/usr/sbin/userdel"] == "tools"


def test_mkdir_identification_failure_is_incomplete(monkeypatch, tmp_path):
    s, path = state(), tmp_path / "new"
    monkeypatch.setattr(Path, "lstat", lambda *_: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        installer.directory(path, 0o755, s)
    assert s["uncertain_mutation"] is True and installer.rollback(s, {}) is False
    assert s["dirs"] == []  # Never delete an unidentified inode.


@pytest.mark.parametrize("timeout", [False, True])
def test_process_cleanup_only_kills_owned_unreaped_group(monkeypatch, timeout):
    events = []

    class Process:
        pid = 12345
        stdout = None
        reaped = False

        def wait(self, timeout):
            events.append("wait")
            if not self.reaped and timeout > 1 and events.count("wait") == 1 and globals_timeout:
                raise subprocess.TimeoutExpired("fixed", timeout)
            self.reaped = True
            return 0

        def poll(self):
            return 0 if self.reaped else None

    globals_timeout = timeout

    def spawn(argv, **kwargs):
        assert kwargs["start_new_session"] and kwargs["close_fds"] and not kwargs["shell"]
        assert kwargs["cwd"] == "/" and kwargs["env"] == {"LANG": "C", "LC_ALL": "C"}
        assert kwargs["stderr"] == subprocess.DEVNULL
        return Process()

    monkeypatch.setattr(installer.subprocess, "Popen", spawn)
    monkeypatch.setattr(installer.os, "killpg", lambda pid, _: events.append(("kill", pid)))
    if timeout:
        with pytest.raises(installer.InstallError, match="command_timeout"):
            installer.run(("fixed",), 5)
        assert events == ["wait", ("kill", 12345), "wait"]
    else:
        assert installer.run(("fixed",), 5) == b""
        assert events == ["wait"]  # Never kill a reaped numeric PGID.


def test_missing_sealing_capability_blocks_preflight(monkeypatch):
    monkeypatch.setattr(installer, "entry_error", lambda: None)
    monkeypatch.setattr(installer, "fcntl", SimpleNamespace())
    with pytest.raises(installer.InstallError, match="sealed_launch_unavailable"):
        installer.preflight()


def test_output_limit_kills_owned_child_and_returns_no_output(monkeypatch):
    events = []
    stream = SimpleNamespace(fileno=lambda: 7, close=lambda: events.append("close"))
    process = SimpleNamespace(pid=12345, stdout=stream, poll=lambda: None,
                              wait=lambda **_: events.append("wait"))

    class Selector:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def register(self, *_):
            pass

        def get_map(self):
            return {7: True}

        def select(self, *_):
            return [(SimpleNamespace(fileobj=stream), None)]

    monkeypatch.setattr(installer.subprocess, "Popen", lambda *_a, **_k: process)
    monkeypatch.setattr(installer.selectors, "DefaultSelector", Selector)
    monkeypatch.setattr(installer.os, "read", lambda *_: b"x" * (installer.MAX_BYTES + 1))
    monkeypatch.setattr(installer.os, "killpg", lambda pid, _: events.append(("kill", pid)))
    with pytest.raises(installer.InstallError, match="output_limit"):
        installer.run(("fixed",), 50, output=True)
    assert events == [("kill", 12345), "wait", "close"]


@pytest.mark.parametrize("complete,status", [(True, "blocked"), (False, "rollback_incomplete")])
def test_postmutation_failure_receipt_is_fixed_and_honest(monkeypatch, capsys, complete, status):
    monkeypatch.setattr(installer, "preflight", lambda: {"hashes": {}})
    monkeypatch.setattr(installer, "install", lambda *_: (_ for _ in ()).throw(OSError("SECRET")))
    monkeypatch.setattr(installer, "rollback", lambda *_: complete)
    assert installer.main() == 1
    output = capsys.readouterr().out
    assert "SECRET" not in output
    receipt = json.loads(output)
    assert receipt["status"] == status and receipt["error"] == "installation_failed"
    assert receipt["local_preflight_passed"] and receipt["tat_created"] is False


def prepared_package():
    root = Path(__file__).resolve().parents[1]
    source = (root / "scripts/ops_host_inventory_install.py").read_bytes()
    report = (root / "scripts/ops_host_inventory.py").read_bytes()
    assert b"'''" not in report and source.count(b'REPORT_SOURCE = b""') == 1
    return source.replace(b'REPORT_SOURCE = b""', b"REPORT_SOURCE = rb'''" + report + b"'''")


def delivery():
    root = Path(__file__).resolve().parents[1]
    return json.loads((root / "deployment/server-reference/ops.connection.template.json").read_text())["installation_review_manifest"]["package_delivery"]


def test_package_is_exact_readable_source_and_disabled_manifest():
    package, manifest = prepared_package(), delivery()
    assert len(package) == manifest["package_bytes"] < 65536
    assert hashlib.sha256(package).hexdigest() == manifest["package_sha256"]
    ast.parse(package, feature_version=(3, 10))
    launch = manifest["launcher_content"].encode()
    assert len(launch) == manifest["launcher_bytes"] < 2000
    assert hashlib.sha256(launch).hexdigest() == manifest["launcher_sha256"]
    assert manifest["enabled"] is manifest["execution_supported"] is False
    assert manifest["network_or_tat_or_grant_actions"] is False


@pytest.mark.parametrize("failure", [None, "size", "type", "hash", "seal", "unsupported"])
def test_launcher_snapshot_hash_and_seal_before_fixed_exec(failure, capsys):
    data, manifest, events, buffer = prepared_package(), delivery(), [], bytearray()
    if failure == "hash":
        data = b"!" + data[1:]
    position = 0

    def opening(path, flags):
        assert path == "/tmp/costflow-host-inventory-install-candidate.py"
        assert flags == 15
        events.append("open")
        return 3

    def reading(fd, size):
        nonlocal position
        assert fd == 3 and size <= 4096
        part = data[position:position + size]
        position += len(part)
        return part

    def memfd(*_):
        events.append("memfd")
        if failure == "unsupported":
            raise OSError("private detail")
        return 4

    def writing(fd, part):
        assert fd == 4
        buffer.extend(part)
        return len(part)

    fake_os = SimpleNamespace(
        getuid=lambda: 0, geteuid=lambda: 0, getgid=lambda: 0, getegid=lambda: 0,
        environ={}, chdir=lambda path: events.append(("cwd", path)),
        O_RDONLY=0, O_NOFOLLOW=1, O_NONBLOCK=2, O_CLOEXEC=12,
        MFD_ALLOW_SEALING=2, MFD_CLOEXEC=1, open=opening, read=reading,
        fstat=lambda _: SimpleNamespace(st_mode=stat.S_IFDIR if failure == "type" else stat.S_IFREG,
                                       st_size=len(data) + (1 if failure == "size" else 0)),
        close=lambda fd: events.append(("close", fd)), memfd_create=memfd, write=writing,
        set_inheritable=lambda fd, flag: events.append(("inherit", fd, flag)),
        closerange=lambda low, high: events.append(("close-range", low, high)),
        execve=lambda path, argv, env: events.append(("exec", path, argv, env)),
    )

    def sealing(fd, operation, *args):
        assert fd == 4
        if args:
            assert args == (15,) and bytes(buffer) == data
            events.append("sealed")
        return 0 if failure == "seal" else 15

    modules = {"os": fake_os, "sys": SimpleNamespace(exit=lambda code: (_ for _ in ()).throw(SystemExit(code))),
               "stat": stat, "hashlib": hashlib, "fcntl": SimpleNamespace(
                   F_SEAL_WRITE=8, F_SEAL_GROW=4, F_SEAL_SHRINK=2, F_SEAL_SEAL=1,
                   F_ADD_SEALS=1033, F_GET_SEALS=1034, fcntl=sealing)}
    imports = dict(vars(builtins), __import__=lambda name, *_a, **_k: modules[name])
    body = manifest["launcher_content"].split("COSTFLOW_FIXED_INSTALL'\n", 1)[1].rsplit("COSTFLOW_FIXED_INSTALL\n", 1)[0]
    code = compile(ast.parse(body, feature_version=(3, 10)), "fixed-launcher", "exec")
    if failure:
        with pytest.raises(SystemExit) as exc:
            exec(code, {"__builtins__": imports})  # Fake OS only; never execute uploaded package.
        assert exc.value.code == 1
        assert json.loads(capsys.readouterr().out)["error"] == "upload_or_sealed_launch_failed"
        assert not any(isinstance(e, tuple) and e[0] == "exec" for e in events)
    else:
        exec(code, {"__builtins__": imports})
        assert events.index(("close", 3)) < events.index("memfd") < events.index("sealed")
        assert events[-1] == ("exec", "/usr/bin/python3.10",
                              ["/usr/bin/python3.10", "-I", "-S", "-B", "/proc/self/fd/4"],
                              {"LANG": "C", "LC_ALL": "C"})

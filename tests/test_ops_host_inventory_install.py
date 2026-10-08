"""Synthetic installer checks; never run account tools, Docker or production."""

import ast
import builtins
import hashlib
import json
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

if sys.platform != "linux":
    pytest.skip("sealed Ubuntu host installer requires Linux accounts and memfd", allow_module_level=True)

from scripts import ops_host_inventory_install as installer  # noqa: E402 -- Linux-only owner APIs


@pytest.fixture(autouse=True)
def no_identity_changes(monkeypatch):
    monkeypatch.setattr(installer.os, "fchown", lambda *_: None)


def state():
    return dict(files={}, dirs=[], group_created=False, user_created=False,
                group_attempted=False, user_attempted=False, uncertain_mutation=False, uid=None, gid=None,
                created_uid=None, created_gid=None, stage="preflight", rollback_failures=[])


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
    assert "--no-log-init" in calls[1] and "--system" in calls[1]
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


def test_system_account_argv_suppresses_mail_without_invalid_login_defs_key(monkeypatch):
    # Ubuntu shadow 4.8.1 src/useradd.c: --system sets rflg; create_mail()
    # runs only if !rflg, irrespective of /etc/default/useradd mail settings.
    # CREATE_MAIL_SPOOL is not a lib/getdef.c login.defs key for -K.
    # Source provenance and exact paths are in READ_ONLY_HOST_INVENTORY.md.
    account(monkeypatch)
    calls = []

    def command(argv, _prepared):
        calls.append(argv)
        if argv[0] == "/usr/sbin/useradd":
            raise RuntimeError("synthetic stop before account creation")

    monkeypatch.setattr(installer, "command", command)
    monkeypatch.setattr(installer, "directory", lambda *_: pytest.fail("no filesystem mutation"))
    with pytest.raises(RuntimeError, match="synthetic stop"):
        installer.install({}, state())
    argv = calls[1]
    assert "--system" in argv  # Source contract preventing create_mail(), even if defaults say yes.
    assert "--no-create-home" in argv  # Separate home-creation safeguard, not mail suppression.
    assert "-K" not in argv and not any("CREATE_MAIL_SPOOL" in arg for arg in argv)
    assert argv == ("/usr/sbin/useradd", "--system", "--gid", installer.NAME,
                    "--no-create-home", "--home-dir", "/nonexistent", "--shell",
                    "/usr/sbin/nologin", "--password", "!", "--no-log-init", installer.NAME)


@pytest.mark.parametrize("present", ["user", "group", "both"])
def test_current_account_collision_blocks_before_install_or_cleanup(monkeypatch, capsys, present):
    original_account_absent = installer.account_absent
    fake_host(monkeypatch)
    monkeypatch.setattr(installer, "account_absent", original_account_absent)

    def lookup(kind):
        def get(name):
            assert name == installer.NAME
            if present in (kind, "both"):
                return SimpleNamespace()
            raise KeyError(name)
        return get

    monkeypatch.setattr(installer.pwd, "getpwnam", lookup("user"))
    monkeypatch.setattr(installer.grp, "getgrnam", lookup("group"))
    monkeypatch.setattr(installer, "install", lambda *_: pytest.fail("pre-existing account"))
    monkeypatch.setattr(installer, "rollback", lambda *_: pytest.fail("no cleanup authority"))
    assert installer.main() == 1
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "blocked" and receipt["error"] == "account_collision"
    assert receipt["local_preflight_passed"] is False
    assert receipt["grants_changed"] is receipt["tat_created"] is False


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


@pytest.mark.parametrize("tool,database,code", [
    ("groupadd", "/etc/group", 10), ("groupadd", "/etc/gshadow", 10),
    ("useradd", "/etc/passwd", 1), ("useradd", "/etc/shadow", 1),
    ("useradd", "/etc/group", 10), ("useradd", "/etc/gshadow", 10),
])
@pytest.mark.parametrize("text,reason", [
    ("cannot lock {database}; try again later.", "account_database_lock_failed"),
    ("cannot open {database}", "account_database_open_failed"),
    ("failure while writing changes to {database}", "account_database_write_failed"),
])
def test_exact_account_error_reduces_to_fixed_reason(tool, database, code, text, reason):
    message = f"{tool}: {text.format(database=database)}\n".encode()
    failure = installer.account_failure("/usr/sbin/" + tool, code, message)
    detail = installer.failure_detail("create_group" if tool == "groupadd" else "create_user", failure)
    assert detail["returncode"] == code and detail["reason"] == reason
    assert detail["returncode_source"] == "wait"
    assert detail["reason_source"] == "fixed_c_message" and detail["stderr_status"] == "matched"
    assert database not in json.dumps(detail)  # No path/text captures leave the classifier.


@pytest.mark.parametrize("message,code", [
    (b"SECRET TOKEN password=private\n", 10),
    (b"groupadd: cannot lock /etc/group; try again later.\nSECRET\n", 10),
    (b"groupadd: cannot lock /etc/group; try again later.\n", 3),
    (b"useradd: cannot lock /etc/group; try again later.\n", 10),
    (b"groupadd: cannot lock /secret/path; try again later.\n", 10),
    (b"\x1b[31mgroupadd: cannot lock /etc/group; try again later.\n", 10),
    (b"\xff\x00SECRET", 255), (b"", -9),
])
def test_unknown_stderr_and_mismatched_status_never_escape(message, code):
    failure = installer.account_failure("/usr/sbin/groupadd", code, message)
    detail = installer.failure_detail("create_group", failure)
    assert detail["returncode"] == code and detail["reason_source"] != "fixed_c_message"
    assert detail["stderr_status"] == ("unrecognized" if message else "empty")
    assert "SECRET" not in json.dumps(detail) and "/secret" not in json.dumps(detail)
    if code == -9:
        assert detail["reason"] == "command_terminated_by_signal"


def fake_account_process(monkeypatch, chunks, returncode=10, timeout=False, cleanup_error=False,
                         exited_before_cleanup=False):
    """Only fake descriptors/processes; no real tools, account records or identities."""
    events, pieces = [], iter(chunks)
    stream = SimpleNamespace(fileno=lambda: 7, close=lambda: events.append("close"))

    class Process:
        pid = 12345
        stdout = None
        stderr = stream
        reaped = False

        def wait(self, timeout):
            events.append("wait")
            if globals_timeout and not self.reaped and timeout > 1:
                raise subprocess.TimeoutExpired("SECRET", timeout)
            self.reaped = True
            return returncode

        def poll(self):
            return returncode if self.reaped or exited_before_cleanup else None

    class Selector:
        active = True

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def register(self, fileobj, _):
            assert fileobj is stream

        def unregister(self, _):
            self.active = False

        def get_map(self):
            return {7: True} if self.active else {}

        def select(self, _):
            return [(SimpleNamespace(fileobj=stream), None)]

    globals_timeout = timeout

    def spawn(argv, **kwargs):
        events.append(tuple(argv))
        assert kwargs["stdout"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.PIPE
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["env"] == {"LANG": "C", "LC_ALL": "C"}
        assert kwargs["cwd"] == "/" and kwargs["close_fds"] and kwargs["start_new_session"]
        assert kwargs["shell"] is False
        return Process()

    def read(fd, limit):
        assert fd == 7 and limit == 4096
        result = next(pieces, b"")
        assert len(result) <= limit
        return result

    def kill(pid, _):
        events.append(("kill", pid))
        if cleanup_error:
            raise PermissionError(1, "SECRET cleanup")

    monkeypatch.setattr(installer.subprocess, "Popen", spawn)
    monkeypatch.setattr(installer.selectors, "DefaultSelector", Selector)
    monkeypatch.setattr(installer.os, "read", read)
    monkeypatch.setattr(installer.os, "killpg", kill)
    return events


def test_account_process_retains_status_and_classifies_split_stderr(monkeypatch):
    events = fake_account_process(monkeypatch, [b"groupadd: cannot lock /etc/", b"group; try again later.\n"])
    with pytest.raises(installer.InstallError, match="command_failed") as caught:
        installer.run(("/usr/sbin/groupadd", "--system", installer.NAME), 5)
    assert caught.value.diagnostic["returncode"] == 10
    assert caught.value.diagnostic["reason"] == "account_database_lock_failed"
    assert events[-2:] == ["wait", "close"] and ("kill", 12345) not in events


def test_account_stderr_limit_has_no_raw_output_and_kills_only_owned_child(monkeypatch):
    events = fake_account_process(monkeypatch, [b"SECRET" + b"x" * 4090, b"!"])
    with pytest.raises(installer.InstallError, match="diagnostic_limit") as caught:
        installer.run(("/usr/sbin/groupadd", "--system", installer.NAME), 5)
    detail = installer.failure_detail("create_group", caught.value)
    assert detail["returncode"] is None and detail["stderr_status"] == "limit_reached"
    assert detail["returncode_source"] == "unobserved"  # Never report cleanup SIGKILL as the original status.
    assert detail["reason"] == "account_stderr_limit" and "SECRET" not in json.dumps(detail)
    assert events[-3:] == [("kill", 12345), "wait", "close"]


@pytest.mark.parametrize("cleanup_error", [False, True])
def test_timeout_remains_primary_even_if_process_cleanup_fails(monkeypatch, cleanup_error):
    fake_account_process(monkeypatch, [b"SECRET"], timeout=True, cleanup_error=cleanup_error)
    with pytest.raises(installer.InstallError, match="command_timeout") as caught:
        installer.run(("/usr/sbin/useradd",), 5)
    detail = installer.failure_detail("create_user", caught.value)
    assert detail["returncode"] is None
    assert detail["returncode_source"] == "unobserved"
    assert detail["process_cleanup_incomplete"] is cleanup_error
    assert "SECRET" not in json.dumps(detail)


def test_spawn_os_error_retains_only_errno(monkeypatch):
    def spawn(*_a, **_k):
        raise FileNotFoundError(2, "SECRET", "/private/account")

    monkeypatch.setattr(installer.subprocess, "Popen", spawn)
    with pytest.raises(installer.InstallError, match="command_os_error") as caught:
        installer.run(("/usr/sbin/groupadd",), 5)
    detail = installer.failure_detail("create_group", caught.value)
    assert detail["os_errno"] == 2 and detail["returncode"] is None
    assert "SECRET" not in json.dumps(detail) and "/private" not in json.dumps(detail)


@pytest.mark.parametrize("error_type", [ValueError, RuntimeError, KeyboardInterrupt])
def test_unexpected_process_error_is_not_replaced_by_cleanup_failure(monkeypatch, error_type):
    fake_account_process(monkeypatch, [], cleanup_error=True)

    def read(*_):
        raise error_type("SECRET original failure")

    monkeypatch.setattr(installer.os, "read", read)
    with pytest.raises(installer.InstallError, match="installation_failed") as caught:
        installer.run(("/usr/sbin/groupadd",), 5)
    detail = installer.failure_detail("create_group", caught.value)
    assert detail["reason"] == "installation_failed" and detail["process_cleanup_incomplete"]
    assert "SECRET" not in json.dumps(detail)


@pytest.mark.parametrize("returncode", [0, 10, -9])
def test_limit_keeps_status_observed_before_cleanup_without_relabeling_primary(monkeypatch, returncode):
    events = fake_account_process(monkeypatch, [b"x" * 4096, b"!"], returncode=returncode,
                                  exited_before_cleanup=True)
    with pytest.raises(installer.InstallError, match="diagnostic_limit") as caught:
        installer.run(("/usr/sbin/groupadd",), 5)
    detail = installer.failure_detail("create_group", caught.value)
    assert detail["returncode"] == returncode and detail["returncode_source"] == "pre_cleanup_poll"
    assert detail["reason"] == "account_stderr_limit"
    assert ("kill", 12345) not in events and "wait" not in events


def test_uncertain_process_cleanup_forces_incomplete_even_if_tracked_rollback_succeeds(monkeypatch, capsys):
    monkeypatch.setattr(installer, "preflight", lambda: {})
    rolled_back = []

    def install(_prepared, s):
        s["stage"] = "host_report"
        error = installer.InstallError("command_timeout")
        error.diagnostic["process_cleanup_incomplete"] = True
        raise error

    monkeypatch.setattr(installer, "install", install)
    monkeypatch.setattr(installer, "rollback", lambda *_: rolled_back.append(True) or True)
    assert installer.main() == 1
    receipt = json.loads(capsys.readouterr().out)
    assert rolled_back == [True] and receipt["status"] == "rollback_incomplete"
    assert receipt["error"] == "command_timeout" and receipt["failure"]["stage"] == "host_report"
    assert receipt["failure"]["process_cleanup_incomplete"]


@pytest.mark.parametrize("cleanup_error", [KeyboardInterrupt, SystemExit])
def test_cleanup_interrupt_cannot_replace_observed_account_failure(monkeypatch, cleanup_error):
    fake_account_process(monkeypatch, [b"SECRET"], returncode=10)
    # The owned process already exited; interrupt only closing its diagnostic pipe.
    def stream_close():
        raise cleanup_error("SECRET cleanup")

    original_spawn = installer.subprocess.Popen

    def spawn(*args, **kwargs):
        process = original_spawn(*args, **kwargs)
        process.stderr.close = stream_close
        return process

    monkeypatch.setattr(installer.subprocess, "Popen", spawn)
    with pytest.raises(installer.InstallError, match="command_failed") as caught:
        installer.run(("/usr/sbin/groupadd",), 5)
    detail = installer.failure_detail("create_group", caught.value)
    assert detail["returncode"] == 10 and detail["returncode_source"] == "wait"
    assert detail["process_cleanup_incomplete"] and "SECRET" not in json.dumps(detail)


@pytest.mark.parametrize("returncode", [0, 10])
def test_account_stderr_exact_limit_is_bounded_and_never_returned(monkeypatch, capsys, returncode):
    fake_account_process(monkeypatch, [b"SECRET" + b"x" * 4090], returncode=returncode)
    if returncode == 0:
        assert installer.run(("/usr/sbin/groupadd",), 5) == b""
    else:
        with pytest.raises(installer.InstallError, match="command_failed") as caught:
            installer.run(("/usr/sbin/groupadd",), 5)
        assert caught.value.diagnostic["returncode"] == 10
        assert caught.value.diagnostic["stderr_status"] == "unrecognized"
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


@pytest.mark.parametrize("primary_tool,rollback_code", [("groupadd", None), ("useradd", None), ("useradd", 8)])
def test_actual_account_failure_receipt_preserves_primary_stage_before_rollback(
        monkeypatch, capsys, primary_tool, rollback_code):
    account(monkeypatch)
    calls = []
    monkeypatch.setattr(installer, "preflight", lambda: {})
    monkeypatch.setattr(installer, "directory", lambda *_: pytest.fail("must not reach files"))

    def command(argv, _):
        calls.append(argv[0])
        if argv[0] == "/usr/sbin/" + primary_tool:
            raise installer.account_failure(argv[0], 10, b"SECRET original error")
        if argv[0] == "/usr/sbin/groupdel" and rollback_code is not None:
            raise installer.account_failure(argv[0], rollback_code, b"SECRET rollback error")

    monkeypatch.setattr(installer, "command", command)
    assert installer.main() == 1
    raw = capsys.readouterr().out
    assert "SECRET" not in raw
    receipt = json.loads(raw)
    assert receipt["status"] == "rollback_incomplete" and receipt["error"] == "command_failed"
    assert receipt["report_uid"] is receipt["report_gid"] is None
    assert receipt["failure"]["stage"] == ("create_group" if primary_tool == "groupadd" else "create_user")
    assert receipt["failure"]["returncode"] == 10
    assert "/usr/sbin/userdel" not in calls
    if primary_tool == "groupadd":
        assert calls == ["/usr/sbin/groupadd"]
    else:
        assert calls == ["/usr/sbin/groupadd", "/usr/sbin/useradd", "/usr/sbin/groupdel"]
    if rollback_code is None:
        assert receipt["rollback_failures"] == []
    else:
        assert len(receipt["rollback_failures"]) == 1
        assert receipt["rollback_failures"][0]["stage"] == "rollback_group"
        assert receipt["rollback_failures"][0]["returncode"] == rollback_code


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
    chunks = manifest["launcher_paste_chunks"]
    assert [item["order"] for item in chunks] == [1, 2]
    assert b"".join(item["content"].encode("ascii") for item in chunks) == launch
    for item in chunks:
        chunk = item["content"].encode("ascii")
        assert len(chunk) == item["bytes"] <= 900
        assert hashlib.sha256(chunk).hexdigest() == item["sha256"]
    assert "\nCOSTFLOW_FIXED_INSTALL\n" not in chunks[0]["content"]
    assert chunks[1]["content"].endswith("\nCOSTFLOW_FIXED_INSTALL\n")
    assert manifest["enabled"] is manifest["execution_supported"] is False
    assert manifest["network_or_tat_or_grant_actions"] is False


@pytest.mark.parametrize("failure", [None, "size", "type", "hash", "seal", "unsupported"])
def test_launcher_snapshot_hash_and_seal_before_fixed_exec(failure, capsys):
    data, manifest, events, buffer = prepared_package(), delivery(), [], bytearray()
    if failure == "hash":
        data = b"!" + data[1:]
    position = 0

    def opening(path, flags):
        assert path == "/tmp/costflow-host-inventory-install-v3-fixed.py"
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

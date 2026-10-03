"""Fixed owner-approved host reporter installation; never deploy automatically.

The packaged copy embeds the existing reporter as readable data. Only the
hash-bound sealed-memory launcher may enter main; this repository copy cannot
install. No arguments, network, TAT, credentials, sudoers or Docker-group grant.
"""

import os
import sys


def entry_error():
    if len(sys.argv) != 1 or not __file__.startswith("/proc/self/fd/"):
        return "sealed_launch_required"
    if not __file__[len("/proc/self/fd/"):].isdigit():
        return "sealed_launch_required"
    if (sys.platform != "linux" or sys.executable != "/usr/bin/python3.10"
            or sys.version_info[:3] != (3, 10, 12)
            or not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode)):
        return "isolated_ubuntu_python_required"
    if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (0, 0, 0, 0):
        return "owner_root_required"
    return None


if __name__ == "__main__":
    error = entry_error()
    if error:
        sys.stdout.write('{"schema":"costflow.ops_install_receipt.v1","status":"blocked","error":"' + error + '"}\n')
        raise SystemExit(1)
    os.environ.clear()
    os.chdir("/")

try:
    import fcntl
    import grp
    import hashlib
    import json
    import pwd
    import re
    import selectors
    import signal
    import stat
    import subprocess
    import time
    from pathlib import Path
except Exception:
    if __name__ != "__main__":
        raise
    sys.stdout.write('{"schema":"costflow.ops_install_receipt.v1","status":"blocked","error":"runtime_unavailable"}\n')
    raise SystemExit(1) from None

INSTANCE = "lhins-aj1j9uqu"
SCHEMA = "costflow.ops_install_receipt.v1"
NAME = "costflow-report"
ROOT = Path("/usr/local/libexec/costflow")
CONFIG = Path("/etc/costflow-host-inventory")
HELPER = ROOT / "host-inventory.py"
HELPER_PENDING = ROOT / ".host-inventory.py.pending"
APPROVAL = CONFIG / "approval.json"
APPROVAL_PENDING = CONFIG / ".approval.json.pending"
HELPER_HASH = "13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e"
# Packaging replaces this single literal with the unchanged readable reporter.
REPORT_SOURCE = b""
PINS = {
    "/usr/bin/python3.10": "45692c3da2492563eabf0a8f5dc18d20dc9c34ffe3a18202563e00bae684be91",
    "/usr/bin/docker": "847c97fffe421bc650ddc375068c86fb00841439869a24f8b515e1265a903b76",
    "/usr/bin/env": "9b5a2c349d5f54684960e3282e56dadce404ce27bb136bd3b3f6bc18390d4d40",
    "/usr/bin/timeout": "0618e1ae490fafc2fa57664dae2f6f7c11f469f97e7083406f823d9083d43361",
}
TOOLS = ("/usr/sbin/groupadd", "/usr/sbin/useradd", "/usr/sbin/userdel", "/usr/sbin/groupdel")
REPORT_ARGV = (
    "/usr/bin/env", "-i", "LANG=C", "LC_ALL=C", "/usr/bin/timeout",
    "--signal=TERM", "--kill-after=2s", "45s", "/usr/bin/python3.10",
    "-I", "-S", "-B", str(HELPER),
)
MAX_BYTES = 65536
MAX_DIAGNOSTIC_BYTES = 4096

# Advisory meanings from stock Ubuntu Jammy shadow 4.8.1. Always retain the
# actual numeric status: installed/patched tools may use different meanings.
ACCOUNT_EXIT_REASONS = {
    "/usr/sbin/groupadd": {
        2: "command_syntax_rejected", 3: "account_argument_rejected",
        4: "group_id_unavailable", 9: "account_name_in_use", 10: "group_database_update_failed",
    },
    "/usr/sbin/useradd": {
        1: "password_database_update_failed", 2: "command_syntax_rejected",
        3: "account_argument_rejected", 4: "user_id_unavailable", 6: "primary_group_not_found",
        9: "account_name_in_use", 10: "group_database_update_failed",
        12: "home_creation_failed", 14: "selinux_mapping_update_failed",
        16: "subordinate_user_id_update_failed", 18: "subordinate_group_id_update_failed",
    },
}


class InstallError(Exception):
    """Only fixed internal codes cross stdout."""

    def __init__(self, code, *, returncode=None, reason=None, reason_source="installer_code",
                 stderr_status="not_captured", os_errno=None, returncode_source=None):
        super().__init__(code)
        self.diagnostic = {
            "returncode": returncode, "returncode_source": returncode_source or
            ("unobserved" if returncode is None else "wait"),
            "reason": reason or code, "reason_source": reason_source,
            "stderr_status": stderr_status, "os_errno": os_errno,
            "process_cleanup_incomplete": False,
        }


def fail(code):
    raise InstallError(code)


def trusted(path, kind="file"):
    for item in reversed((path, *path.parents)):
        info = item.lstat()
        leaf = item == path
        if info.st_uid != 0 or stat.S_ISLNK(info.st_mode):
            fail("untrusted_path")
        if leaf and kind == "socket":
            if not stat.S_ISSOCK(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o660 or info.st_gid != 999:
                fail("socket_drift")
        else:
            required = stat.S_ISDIR if not leaf or kind == "directory" else stat.S_ISREG
            if not required(info.st_mode) or info.st_mode & 0o022:
                fail("untrusted_path")
    return info


def file_hash(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 134217728:
            fail("input_limit")
        digest, size = hashlib.sha256(), 0
        while chunk := os.read(fd, 1048576):
            size += len(chunk)
            if size > 134217728:
                fail("input_limit")
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def runtime_trusted():
    allowed = {"/usr/lib/python310.zip", "/usr/lib/python3.10", "/usr/lib/python3.10/lib-dynload"}
    if not set(sys.path) <= allowed:
        fail("untrusted_python_path")
    for module in tuple(sys.modules.values()):
        origin = getattr(module, "__file__", None)
        if origin and module is not sys.modules.get("__main__"):
            path = Path(origin)
            if not path.is_relative_to("/usr/lib/python3.10"):
                fail("untrusted_python_module")
            trusted(path)
    if not absent(Path("/etc/ld.so.preload")):
        fail("loader_review_required")


def account_absent():
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(NAME)
        except KeyError:
            continue
        fail("account_collision")


def preflight():
    error = entry_error()
    if error:
        fail(error)
    if not all(hasattr(fcntl, name) for name in (
            "F_SEAL_WRITE", "F_SEAL_GROW", "F_SEAL_SHRINK", "F_SEAL_SEAL", "F_GET_SEALS")):
        fail("sealed_launch_unavailable")
    fd = int(__file__.rsplit("/", 1)[1])
    seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
    if fcntl.fcntl(fd, fcntl.F_GET_SEALS) & seals != seals:
        fail("sealed_launch_required")
    if len(REPORT_SOURCE) != 21788 or hashlib.sha256(REPORT_SOURCE).hexdigest() != HELPER_HASH:
        fail("report_source_mismatch")
    runtime_trusted()
    hashes = {}
    for name in (*PINS, *TOOLS):
        path = Path(name)
        if not trusted(path).st_mode & 0o111:
            fail("tool_not_executable")
        hashes[name] = file_hash(path)
        if name in PINS and hashes[name] != PINS[name]:
            fail("binary_drift")
    if not trusted(Path("/usr/sbin/nologin")).st_mode & 0o111:
        fail("tool_not_executable")
    release = Path("/usr/lib/os-release")
    trusted(release)
    if release.stat().st_size > 4096:
        fail("input_limit")
    text = release.read_text()
    if not re.search(r"^ID=ubuntu$", text, re.M) or not re.search(r'^VERSION_ID="22\.04"$', text, re.M):
        fail("ubuntu_2204_required")
    if Path("/proc/1/comm").read_text().strip() != "systemd" or os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino:
        fail("host_namespace_required")
    trusted(Path("/run/docker.sock"), "socket")
    for parent in (Path("/usr/local"), Path("/etc")):
        trusted(parent, "directory")
        space = os.statvfs(parent)
        if space.f_bavail * space.f_frsize < 10 * 1024 * 1024:
            fail("insufficient_space")
    libexec_absent = absent(Path("/usr/local/libexec"))
    if not libexec_absent:
        trusted(Path("/usr/local/libexec"), "directory")
    if not absent(ROOT) or not absent(CONFIG):
        fail("target_collision")
    account_absent()
    return {"hashes": hashes, "create_libexec": libexec_absent}


def account_failure(path, returncode, message):
    """Reduce a bounded tool message to constants; never emit bytes or captures."""
    status = "unrecognized" if message else "empty"
    databases = {
        "/usr/sbin/groupadd": {"/etc/group": 10, "/etc/gshadow": 10},
        "/usr/sbin/useradd": {"/etc/passwd": 1, "/etc/shadow": 1,
                              "/etc/group": 10, "/etc/gshadow": 10},
    }
    for database, expected in databases.get(path, {}).items():
        if returncode != expected:
            continue
        tool = path.rsplit("/", 1)[-1]
        for text, reason in (
            (f"cannot lock {database}; try again later.", "account_database_lock_failed"),
            (f"cannot open {database}", "account_database_open_failed"),
            (f"failure while writing changes to {database}", "account_database_write_failed"),
        ):
            if message == f"{tool}: {text}\n".encode("ascii"):
                return InstallError("command_failed", returncode=returncode, reason=reason,
                                    reason_source="fixed_c_message", stderr_status="matched")
    reason = ("command_terminated_by_signal" if returncode < 0 else
              ACCOUNT_EXIT_REASONS.get(path, {}).get(returncode, "unclassified_nonzero_exit"))
    source = ("wait_status" if returncode < 0 else
              "shadow_4_8_1_exit_code" if returncode in ACCOUNT_EXIT_REASONS.get(path, {}) else "wait_status")
    return InstallError("command_failed", returncode=returncode, reason=reason,
                        reason_source=source, stderr_status=status)


def failure_detail(stage, exc):
    if isinstance(exc, InstallError):
        return {"stage": stage, **exc.diagnostic}
    return {"stage": stage, "returncode": None, "returncode_source": "unobserved", "reason": "installation_failed",
            "reason_source": "os_errno" if isinstance(exc, OSError) else "installer_code",
            "stderr_status": "not_captured", "os_errno": exc.errno if isinstance(exc, OSError) else None,
            "process_cleanup_incomplete": False}


def run(argv, seconds, output=False):
    process, primary = None, None
    account_diagnostic = argv[0] in TOOLS and not output
    try:
        process = subprocess.Popen(
            argv, cwd="/", env={"LANG": "C", "LC_ALL": "C"}, shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if output else subprocess.DEVNULL,
            stderr=subprocess.PIPE if account_diagnostic else subprocess.DEVNULL,
            close_fds=True, start_new_session=True,
        )
        data, diagnostic, expires = bytearray(), bytearray(), time.monotonic() + seconds
        if output or account_diagnostic:
            with selectors.DefaultSelector() as selector:
                stream = process.stdout if output else process.stderr
                selector.register(stream, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = expires - time.monotonic()
                    if remaining <= 0:
                        fail("command_timeout")
                    for event, _ in selector.select(remaining):
                        chunk = os.read(event.fileobj.fileno(), 4096)
                        if not chunk:
                            selector.unregister(event.fileobj)
                        else:
                            if account_diagnostic:
                                if len(diagnostic) + len(chunk) > MAX_DIAGNOSTIC_BYTES:
                                    raise InstallError("diagnostic_limit", reason="account_stderr_limit",
                                                       stderr_status="limit_reached")
                                diagnostic.extend(chunk)
                            else:
                                data.extend(chunk)
                            if len(data) > MAX_BYTES:
                                fail("output_limit")
        returncode = process.wait(timeout=max(0, expires - time.monotonic()))
        if returncode != 0:
            if account_diagnostic:
                raise account_failure(argv[0], returncode, bytes(diagnostic))
            raise InstallError("command_failed", returncode=returncode,
                               reason="command_terminated_by_signal" if returncode < 0 else "unclassified_nonzero_exit",
                               reason_source="wait_status")
        return bytes(data)
    except InstallError as exc:
        primary = exc
        raise
    except subprocess.TimeoutExpired:
        primary = InstallError("command_timeout")
        raise primary from None
    except OSError as exc:
        primary = InstallError("command_os_error", reason="command_os_error",
                               reason_source="os_errno", os_errno=exc.errno)
        raise primary from None
    except BaseException:
        primary = InstallError("installation_failed")
        raise primary from None
    finally:
        if process is not None:
            body_failed, cleanup_error, observed = primary is not None, None, None
            try:
                observed = process.poll()  # Observe BEFORE any cleanup kill.
                if observed is None:  # Unreaped owned leader: PGID cannot have been reused.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=1)
                elif primary is not None and primary.diagnostic["returncode"] is None:
                    primary.diagnostic["returncode"] = observed
                    primary.diagnostic["returncode_source"] = "pre_cleanup_poll"
            except BaseException as exc:
                cleanup_error = exc
            for stream in (getattr(process, "stdout", None), getattr(process, "stderr", None)):
                try:
                    if stream:
                        stream.close()
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
            if cleanup_error is not None:
                if primary is None:
                    primary = cleanup_error if isinstance(cleanup_error, InstallError) else InstallError(
                        "command_cleanup_failed", returncode=observed,
                        returncode_source="unobserved" if observed is None else "pre_cleanup_poll",
                        reason="command_cleanup_interrupted" if isinstance(cleanup_error, (KeyboardInterrupt, SystemExit)) else "command_cleanup_failed",
                        os_errno=cleanup_error.errno if isinstance(cleanup_error, OSError) else None)
                    if observed is not None and primary.diagnostic["returncode"] is None:
                        primary.diagnostic["returncode"] = observed
                        primary.diagnostic["returncode_source"] = "pre_cleanup_poll"
                primary.diagnostic["process_cleanup_incomplete"] = True
                if not body_failed:
                    raise primary from None


def command(argv, prepared):
    path = Path(argv[0])
    trusted(path)
    if file_hash(path) != prepared["hashes"][str(path)]:
        fail("tool_drift")
    return run(argv, 5)


def directory(path, mode, state):
    state["uncertain_mutation"] = True
    os.mkdir(path, mode)
    info = path.lstat()
    state["dirs"].append((path, info.st_dev, info.st_ino))
    state["uncertain_mutation"] = False
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, mode)
        os.fchown(fd, 0, 0)
    finally:
        os.close(fd)


def write_new(path, data, mode, state):
    state["uncertain_mutation"] = True
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        state["files"][path] = (info.st_dev, info.st_ino, hashlib.sha256(b"").hexdigest())
        state["uncertain_mutation"] = False
        offset = 0
        while offset < len(data):
            state["uncertain_mutation"] = True
            count = os.write(fd, data[offset:])
            if count <= 0:
                fail("write_failed")
            offset += count
            state["files"][path] = (info.st_dev, info.st_ino, hashlib.sha256(data[:offset]).hexdigest())
            state["uncertain_mutation"] = False
        os.fsync(fd)
        os.fchmod(fd, mode)
        os.fchown(fd, 0, 0)
    finally:
        os.close(fd)


def promote(source, target, state):
    state["uncertain_mutation"] = True
    os.link(source, target, follow_symlinks=False)  # EEXIST refuses overwrite.
    state["files"][target] = state["files"][source]
    state["uncertain_mutation"] = False
    state["uncertain_mutation"] = True
    os.unlink(source)
    del state["files"][source]
    state["uncertain_mutation"] = False


def owned_file(path, item):
    info = path.lstat()
    if (info.st_dev, info.st_ino) != item[:2] or info.st_uid != 0 or info.st_gid != 0 or info.st_mode & 0o022:
        fail("rollback_drift")
    if not stat.S_ISREG(info.st_mode) or file_hash(path) != item[2]:
        fail("rollback_drift")


def checked_account(state):
    user, group = pwd.getpwnam(NAME), grp.getgrnam(NAME)
    if (not 0 < user.pw_uid < 65534 or not 0 < group.gr_gid < 65534 or group.gr_gid == 999
            or user.pw_gid != group.gr_gid or user.pw_dir != "/nonexistent"
            or user.pw_shell != "/usr/sbin/nologin" or group.gr_mem
            or os.getgrouplist(NAME, group.gr_gid) != [group.gr_gid]):
        fail("account_readback_failed")
    state["uid"], state["gid"] = user.pw_uid, group.gr_gid


def remove_owned(path, item):
    owned_file(path, item)
    os.unlink(path)


def rollback(state, prepared):
    # An interrupted account tool may have changed NSS without returning success.
    # Never claim removal of a creation we cannot identify safely.
    complete = not (state["uncertain_mutation"]
                    or (state["group_attempted"] and not state["group_created"])
                    or (state["user_attempted"] and not state["user_created"]))
    for path, item in reversed(tuple(state["files"].items())):
        try:
            remove_owned(path, item)
        except Exception:
            complete = False
    for path, dev, ino in reversed(state["dirs"]):
        try:
            info = path.lstat()
            if (info.st_dev, info.st_ino) != (dev, ino) or info.st_uid != 0 or info.st_gid != 0:
                fail("rollback_drift")
            os.rmdir(path)  # Empty newly-created directories only.
        except Exception:
            complete = False
    if state["user_created"]:
        try:
            checked_account(state)
            if state["uid"] != state["created_uid"] or state["gid"] != state["created_gid"]:
                fail("rollback_drift")
            command(("/usr/sbin/userdel", NAME), prepared)  # No force, home or file deletion.
        except Exception as exc:
            complete = False
            state.setdefault("rollback_failures", []).append(failure_detail("rollback_user", exc))
    if state["group_created"]:
        try:
            group = grp.getgrnam(NAME)
            if group.gr_gid != state["created_gid"] or group.gr_mem:
                fail("rollback_drift")
            command(("/usr/sbin/groupdel", NAME), prepared)
        except Exception as exc:
            complete = False
            state.setdefault("rollback_failures", []).append(failure_detail("rollback_group", exc))
    return complete


def install(prepared, state):
    state["stage"] = "create_group"
    state["group_attempted"] = True
    command(("/usr/sbin/groupadd", "--system", NAME), prepared)
    state["group_created"] = True
    state["stage"] = "group_readback"
    state["created_gid"] = grp.getgrnam(NAME).gr_gid
    if not 0 < state["created_gid"] < 65534 or state["created_gid"] == 999:
        fail("account_readback_failed")
    state["user_attempted"] = True
    state["stage"] = "create_user"
    command(("/usr/sbin/useradd", "--system", "--gid", NAME, "--no-create-home", "--home-dir",
             "/nonexistent", "--shell", "/usr/sbin/nologin", "--password", "!",
             "--no-log-init", "-K", "CREATE_MAIL_SPOOL=no", NAME), prepared)
    state["user_created"] = True
    state["stage"] = "account_readback"
    state["created_uid"] = pwd.getpwnam(NAME).pw_uid
    checked_account(state)
    state["stage"] = "create_directories"
    if prepared["create_libexec"]:
        directory(Path("/usr/local/libexec"), 0o755, state)
    directory(ROOT, 0o755, state)
    directory(CONFIG, 0o755, state)
    directory(CONFIG / "docker", 0o700, state)
    state["stage"] = "write_helper"
    write_new(HELPER_PENDING, REPORT_SOURCE, 0o755, state)
    promote(HELPER_PENDING, HELPER, state)
    state["stage"] = "write_disabled_approval"
    approval = {
        "schema": "costflow.host_inventory_owner_approval.v2", "enabled": False,
        "instance_id": INSTANCE, "script_sha256": HELPER_HASH,
        "python_sha256": PINS["/usr/bin/python3.10"], "docker_sha256": PINS["/usr/bin/docker"],
        "report_uid": state["uid"], "report_gid": state["gid"], "metadata_sha256": None,
    }
    write_new(APPROVAL_PENDING, json.dumps(approval, separators=(",", ":")).encode(), 0o600, state)
    promote(APPROVAL_PENDING, APPROVAL, state)
    state["stage"] = "verify_installation"
    for path, item in state["files"].items():
        trusted(path)
        if file_hash(path) != item[2]:
            fail("installed_hash_mismatch")
    for name, expected in PINS.items():
        trusted(Path(name))
        if file_hash(Path(name)) != expected:
            fail("binary_drift")
    checked_account(state)
    state["stage"] = "enable_approval"
    approval["enabled"] = True
    write_new(APPROVAL_PENDING, json.dumps(approval, separators=(",", ":")).encode(), 0o600, state)
    owned_file(APPROVAL, state["files"][APPROVAL])
    # Only our disabled root-owned inode in our newly created trusted directory.
    # Concurrent hostile root changes are outside the trusted-owner assumption.
    state["uncertain_mutation"] = True
    os.replace(APPROVAL_PENDING, APPROVAL)
    state["files"][APPROVAL] = state["files"].pop(APPROVAL_PENDING)
    state["uncertain_mutation"] = False
    state["stage"] = "host_report"
    raw = run(REPORT_ARGV, 50, output=True)
    report = json.loads(raw)
    if (set(report) != {"schema", "status", "routine_sha256", "instance_id", "observed_at", "host", "containers", "recovery_metadata"}
            or report["schema"] != "costflow.read_only_host_inventory.v2" or report["status"] != "observed"
            or report["instance_id"] != INSTANCE or report["routine_sha256"] != HELPER_HASH):
        fail("report_not_accepted")
    return report


def main():
    state = {"files": {}, "dirs": [], "group_created": False, "user_created": False,
             "group_attempted": False, "user_attempted": False, "uncertain_mutation": False,
             "uid": None, "gid": None, "created_uid": None, "created_gid": None,
             "stage": "preflight", "rollback_failures": []}
    prepared = None

    def timed_out(_signum, _frame):
        fail("time_limit")

    signal.signal(signal.SIGALRM, timed_out)
    signal.signal(signal.SIGTERM, timed_out)
    signal.setitimer(signal.ITIMER_REAL, 90)
    try:
        prepared = preflight()  # EVERY local prerequisite before ANY mutation.
        report = install(prepared, state)
        state["stage"] = "encode_receipt"
        result = {"schema": SCHEMA, "status": "installed_host_only", "instance_id": INSTANCE,
                  "report_uid": state["uid"], "report_gid": state["gid"],
                  "helper_sha256": HELPER_HASH, "tool_sha256": prepared["hashes"],
                  "tat_created": False, "grants_changed": False, "report": report}
        output = json.dumps(result, separators=(",", ":"), allow_nan=False)
        if len(output.encode()) + 1 > MAX_BYTES:
            fail("output_limit")
        print(output)
        return 0
    except BaseException as exc:
        signal.setitimer(signal.ITIMER_REAL, 0)
        failure = failure_detail(state["stage"], exc)  # Freeze the PRIMARY cause before rollback.
        complete = True if prepared is None else rollback(state, prepared)
        complete = complete and not failure["process_cleanup_incomplete"]
        code = str(exc) if isinstance(exc, InstallError) else "installation_failed"
        print(json.dumps({"schema": SCHEMA, "status": "blocked" if complete else "rollback_incomplete",
                          "error": code, "local_preflight_passed": prepared is not None,
                          "report_uid": state["uid"], "report_gid": state["gid"],
                          "grants_changed": False, "tat_created": False, "failure": failure,
                          "rollback_failures": state["rollback_failures"]}, separators=(",", ":")))
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    raise SystemExit(main())

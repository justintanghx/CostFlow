import re,selectors,subprocess
VERSION_RSS_WATCH_BYTES=128*1024*1024
class IdentityError(Exception):
    """Only fixed codes; never emit provider/config/OS exception messages."""

def identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )

def stop(child):
    if child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    child.wait(timeout=2)

def child_memory(pid):
    """Read only the owned child's accounting, never argv/environment/other PIDs."""
    try:
        with open("/proc/" + str(pid) + "/status", encoding="ascii") as handle:
            text = handle.read(16384)
        values = [
            int(value) * 1024 for value in re.findall(r"^Vm(?:RSS|HWM):\s+(\d+) kB$", text, re.M)
        ]
        return max(values) if values else None
    except (OSError, ValueError):
        return None

def capture_owned(
    argv, pass_fds=(), seconds=8, output_limit=8192, rss_watch=VERSION_RSS_WATCH_BYTES
):
    """One bounded local child; polling watchdog is not a kernel memory cap."""
    child = subprocess.Popen(
        argv,
        pass_fds=pass_fds,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"LANG": "C", "LC_ALL": "C"},
        cwd="/",
        start_new_session=True,
    )
    streams = selectors.DefaultSelector()
    chunks = {"out": bytearray(), "err": bytearray()}
    deadline, peak = time.monotonic() + seconds, 0
    try:
        for stream, name in ((child.stdout, "out"), (child.stderr, "err")):
            streams.register(stream, selectors.EVENT_READ, name)
        while streams.get_map():
            if time.monotonic() >= deadline:
                raise IdentityError("version_deadline")
            measured = child_memory(child.pid)
            if measured is not None:
                peak = max(peak, measured)
                if measured > rss_watch:
                    raise IdentityError("version_rss_watch_exceeded")
            for key, _event in streams.select(min(0.05, max(0, deadline - time.monotonic()))):
                block = os.read(key.fileobj.fileno(), 1024)
                if not block:
                    streams.unregister(key.fileobj)
                else:
                    chunks[key.data].extend(block)
                    if sum(map(len, chunks.values())) > output_limit:
                        raise IdentityError("version_output_limit")
        status = child.wait(timeout=max(0.01, deadline - time.monotonic()))
        peak = max(peak, int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss) * 1024)
        if peak > rss_watch:
            raise IdentityError("version_rss_peak_exceeded")
        return status, bytes(chunks["out"]), bool(chunks["err"]), peak
    finally:
        streams.close()
        stop(child)
        child.stdout.close()
        child.stderr.close()

"""One approved existing-grant quota/two-key observation; no transfer or discovery.

The small owner artifact embeds only the existing local helper's process capture
functions. This template imports them for repository tests. It never runs on
import and has no configurable account, path, command or credential interface.
"""

import configparser
import datetime
import hashlib
import json
import os
import re
import resource
import signal
import stat
import sys
import time



SCHEMA = "costflow.existing_onedrive_metadata.v2"
BASE = "/"
BINARY = "/usr/local/bin/rclone"
BINARY_SIZE = 78778530
BINARY_SHA = "9700aa1273ac73d6d0833c43ba63fe830516422cb131960b8c1a24ced789cba0"
CONFIG = "/home/ubuntu/.config/rclone/rclone.conf"
DRIVE_SHA = "f794fb50c3e0ede394954bdb34a5e3b4d5f3e4264e7b91dc5894e64d800c3a7a"
ROUTE = "onedrive:CostFlowBackups"
KEYS = ("hourly/costflow-20261003-210001.dump.zst", "daily/costflow-20261003.dump.zst")
DIRECTORY_OWNERS = (0, 1000)
FILE_OWNERS = (0,)
CONFIG_GROUPS = (0, 1000)
RSS_WATCH = 224 * 1024 * 1024
PARENT_BUDGET = 32 * 1024 * 1024
CAPTURE_BYTES = 256 * 1024
COMMON = ["--config", CONFIG, "--ask-password=false", "--log-level", "ERROR",
          "--stats", "0", "--retries", "1", "--low-level-retries", "1",
          "--contimeout", "8s", "--timeout", "15s"]


def available_memory():
    """One aggregate host observation; no invented free-memory floor."""
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            text = handle.read(8192)
        match = re.search(r"^MemAvailable:\s+(\d+) kB$", text, re.M)
        return int(match[1]) * 1024 if match else None
    except (OSError, ValueError):
        return None


def checked_open(path, maximum, config=False):
    """Fixed trusted-owner chain; no-follow leaf and fd/path identity readback."""
    parent = os.open(BASE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        parts = path.strip("/").split("/")
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = nxt
            info = os.fstat(parent)
            if info.st_uid not in DIRECTORY_OWNERS or info.st_mode & 0o022:
                raise IdentityError("unsafe_path")
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid not in FILE_OWNERS
                or before.st_nlink != 1 or before.st_size > maximum):
            raise IdentityError("unsafe_file")
        if config:
            if stat.S_IMODE(before.st_mode) != 0o600 or before.st_gid not in CONFIG_GROUPS:
                raise IdentityError("unsafe_config")
        elif before.st_mode & 0o022 or not before.st_mode & 0o111:
            raise IdentityError("unsafe_binary")
        current = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if identity(before) != identity(current):
            raise IdentityError("file_changed")
        result = fd, before
        fd = None
        return result
    finally:
        os.close(parent)
        if fd is not None:
            os.close(fd)


def config_read():
    fd, before = checked_open(CONFIG, 65536, config=True)
    try:
        body = os.read(fd, 65537)
        if len(body) != before.st_size or identity(before) != identity(os.fstat(fd)):
            raise IdentityError("config_changed_while_reading")
        current, info = checked_open(CONFIG, 65536, config=True)
        os.close(current)
        if identity(before) != identity(info):
            raise IdentityError("config_changed_while_reading")
        return body
    finally:
        os.close(fd)


def config_binding(body):
    """Credential-bearing INI stays private; token JSON is never decoded here."""
    parser = configparser.RawConfigParser()
    parser.read_string(body.decode("utf-8"))
    if parser.defaults():
        raise IdentityError("config_outside_scope")
    values = parser._sections["onedrive"]
    allowed = {"type", "drive_id", "drive_type", "region", "token", "client_id", "client_secret"}
    if any(v.strip() for k, v in values.items() if k not in allowed):
        raise IdentityError("config_outside_scope")
    drive = hashlib.sha256(values.get("drive_id", "").encode()).hexdigest()
    if (values.get("type") != "onedrive" or values.get("drive_type") != "personal"
            or values.get("region", "global") != "global" or drive != DRIVE_SHA
            or not values.get("token", "").strip()):
        raise IdentityError("config_binding_mismatch")
    return {k: v for k, v in values.items() if k != "token"}


def binary_open(deadline):
    fd, before = checked_open(BINARY, BINARY_SIZE)
    try:
        if before.st_size != BINARY_SIZE or os.pread(fd, 4, 0) != b"\x7fELF":
            raise IdentityError("binary_binding_mismatch")
        digest = hashlib.sha256()
        while block := os.read(fd, 65536):
            if time.monotonic() > deadline:
                raise IdentityError("time_limit")
            digest.update(block)
        if digest.hexdigest() != BINARY_SHA or identity(before) != identity(os.fstat(fd)):
            raise IdentityError("binary_binding_mismatch")
        return fd, before
    except BaseException:
        os.close(fd)
        raise


def binary_same(before, fd):
    current, info = checked_open(BINARY, BINARY_SIZE)
    os.close(current)
    if identity(info) != identity(before) or identity(os.fstat(fd)) != identity(before):
        raise IdentityError("binary_changed")


def safe_result(body, key=None):
    value = json.loads(body)
    if key is None:
        names = ("total", "used", "free", "trashed")
        if not isinstance(value, dict) or not any(k in value for k in names):
            raise IdentityError("invalid_quota_result")
        return {k: v if type(v := value.get(k)) is int and 0 <= v < 2**63 else None for k in names}
    result = {"key": key, "status": "not_observed", "bytes": None, "mtime": None}
    if value is None:
        return result
    if (not isinstance(value, dict) or value.get("IsDir") is not False
            or value.get("Name") != key.rsplit("/", 1)[1]
            or type(value.get("Size")) is not int or not 0 <= value["Size"] < 2**63):
        raise IdentityError("invalid_object_result")
    stamp = value.get("ModTime")
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})",
                         stamp) if isinstance(stamp, str) else None
    if not match:
        raise IdentityError("invalid_object_result")
    date, fraction, zone = match.groups()
    parseable = date + ("." + fraction.ljust(6, "0")[:6] if fraction else "")
    parsed = datetime.datetime.fromisoformat(parseable + zone.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise IdentityError("invalid_object_result")
    result.update(status="observed", bytes=value["Size"], mtime=stamp)
    return result


def error_code(error):
    codes = {"unsafe_path", "unsafe_file", "unsafe_config", "unsafe_binary", "file_changed",
             "config_changed_while_reading", "config_outside_scope", "config_binding_mismatch",
             "binary_binding_mismatch", "binary_changed", "time_limit", "interrupted",
             "invalid_quota_result", "invalid_object_result", "rclone_nonzero",
             "rclone_stderr", "parent_memory_watch"}
    value = str(error) if isinstance(error, IdentityError) else "local_or_result_failure"
    shared = {"version_deadline": "time_limit", "version_output_limit": "output_limit",
              "version_rss_watch_exceeded": "memory_watch", "version_rss_peak_exceeded": "memory_watch"}
    return shared.get(value, value if value in codes else "local_or_result_failure")


def observe():
    deadline = time.monotonic() + 110
    observed_at = datetime.datetime.now(datetime.timezone.utc).isoformat()  # noqa: UP017 - Python3.10 owner runtime
    result = {"schema": SCHEMA, "observed_at": observed_at,
              "status": "blocked", "route": ROUTE, "rclone_version": "1.74.3",
              "rclone_sha256": BINARY_SHA, "drive_id_sha256": DRIVE_SHA,
              "drive_type": "personal", "effective_region": "global",
              "region_basis": "v1.74.3 default if absent; checked internally",
              "quota": None, "objects": [], "error": None,
              "mem_available_bytes": available_memory(),
              "config_changed": False, "auth_file_state": "unknown",
              "auth_temporary_files_state": "not_inventoried_no_cleanup",
              "token_persistence_verified": False, "private_verified": "unknown",
              "coverage": "unknown", "transfer_performed": False, "peak_child_rss_bytes": 0}
    fd = None
    last = None
    try:
        fd, binary_info = binary_open(deadline)
        last = config_read()
        binding = config_binding(last)
        result["auth_file_state"] = "safe_before_calls"
        if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024 > PARENT_BUDGET:
            raise IdentityError("parent_memory_watch")
        operations = [(None, ["about", ROUTE, "--json"])] + [
            (key, ["lsjson", ROUTE + "/" + key, "--stat", "--files-only", "--no-mimetype"])
            for key in KEYS]
        for key, argv in operations:
            if time.monotonic() >= deadline:
                raise IdentityError("time_limit")
            binary_same(binary_info, fd)
            before = config_read()
            if config_binding(before) != binding:
                raise IdentityError("config_binding_mismatch")
            status, body, stderr, peak = capture_owned(
                ["/proc/self/fd/" + str(fd), *COMMON, *argv], (fd,),
                seconds=min(30, max(0.01, deadline - time.monotonic())),
                output_limit=CAPTURE_BYTES, rss_watch=RSS_WATCH)
            result["peak_child_rss_bytes"] = max(result["peak_child_rss_bytes"], peak)
            after = config_read()
            result["config_changed"] |= before != after
            last = after
            if config_binding(after) != binding:
                raise IdentityError("config_binding_mismatch")
            result["auth_file_state"] = "safe_after_call_persistence_unproven"
            binary_same(binary_info, fd)
            if status:
                raise IdentityError("rclone_nonzero")
            if stderr:
                raise IdentityError("rclone_stderr")
            sanitized = safe_result(body, key)
            if key is None:
                result["quota"] = sanitized
            else:
                result["objects"].append(sanitized)
            result["status"] = "partial_observation"
            if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024 > PARENT_BUDGET:
                raise IdentityError("parent_memory_watch")
        result["status"] = "metadata_observation"
    except Exception as error:
        result["error"] = error_code(error)
        if fd is not None:
            try:
                current = config_read()
                result["config_changed"] |= last is not None and current != last
                config_binding(current)
                result["auth_file_state"] = "safe_after_stop_persistence_unproven"
            except Exception:
                result["auth_file_state"] = "unsafe_or_unknown_after_stop"
    finally:
        if fd is not None:
            os.close(fd)
    return result


def main():
    if (sys.platform != "linux" or sys.executable != "/usr/bin/python3.10"
            or sys.version_info[:2] != (3, 10) or os.geteuid() != 0
            or not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode)):
        print('{"status":"blocked","error":"isolated_owner_console_required"}')
        return 1
    os.environ.clear()
    os.chdir("/")
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    def interrupted(_signum, _frame):
        raise IdentityError("interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        result = observe()
        text = json.dumps(result, ensure_ascii=True, separators=(",", ":"))
        print(text if len(text) <= 8192 else '{"status":"blocked","error":"output_limit"}')
        return 0 if result["error"] is None else 1
    except Exception:
        print('{"status":"blocked","error":"local_or_result_failure"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

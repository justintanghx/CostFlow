"""Fixed local rclone/config identity check; offline template, never a remote client.

Packaging embeds the frozen V3 reader. The existing sealed console launcher
verifies exact packaged bytes. No rclone account command or config mutation.
"""

import os
import sys


def entry_error():
    paths = (__file__, *sys.argv[1:])
    if len(paths) != 2 or any(
        not path.startswith("/proc/self/fd/") or not path.rsplit("/", 1)[1].isdigit()
        for path in paths
    ):
        return "sealed_console_launch_required"
    if (
        sys.platform != "linux"
        or sys.executable != "/usr/bin/python3.10"
        or sys.version_info[:3] != (3, 10, 12)
        or not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode)
    ):
        return "isolated_host_python_required"
    if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (0, 0, 0, 0):
        return "owner_console_root_required"
    return None


if __name__ == "__main__":
    _error = entry_error()
    if _error:
        sys.stdout.write('{"status":"blocked","error":"' + _error + '"}\n')
        raise SystemExit(1)
    os.environ.clear()
    os.chdir("/")

import fcntl  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import resource  # noqa: E402
import selectors  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from pathlib import PurePosixPath  # noqa: E402

SCHEMA = "costflow.onedrive_local_identity.v1"
SUPPORT_SHA256 = "1beb99571918d13d5e7f1c717c03f5e802857533eabe6f68596f53f1608d56ec"
SUPPORT_SIZE = 42429
SUPPORT_SOURCE = b""
UPLOAD = "/tmp/costflow-onedrive-local-identity-owner-20261003.py"
CANDIDATES = ("/usr/local/bin/rclone", "/usr/bin/rclone")
CONFIG = "/home/ubuntu/.config/rclone/rclone.conf"
ALIAS = "onedrive"
PINS = {
    "/usr/bin/python3.10": "45692c3da2492563eabf0a8f5dc18d20dc9c34ffe3a18202563e00bae684be91",
    "/usr/bin/env": "9b5a2c349d5f54684960e3282e56dadce404ce27bb136bd3b3f6bc18390d4d40",
    "/usr/bin/timeout": "0618e1ae490fafc2fa57664dae2f6f7c11f469f97e7083406f823d9083d43361",
}
MAX_BINARY = 256 * 1024 * 1024
MAX_OUTPUT = 8192
VERSION_RSS_WATCH_BYTES = 128 * 1024 * 1024


class IdentityError(Exception):
    """Only fixed codes; never emit provider/config/OS exception messages."""


def fatal_optional(error):
    if str(error) in {"local_identity_deadline_or_interruption", "deadline_exceeded"}:
        raise IdentityError("local_identity_deadline_or_interruption") from None


def support():
    if (
        len(SUPPORT_SOURCE) != SUPPORT_SIZE
        or hashlib.sha256(SUPPORT_SOURCE).hexdigest() != SUPPORT_SHA256
    ):
        raise IdentityError("frozen_reader_binding_invalid")
    result = {"__name__": "costflow_frozen_v3_reader", "__file__": "frozen-v3-reader.py"}
    exec(compile(SUPPORT_SOURCE, result["__file__"], "exec"), result)
    return result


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


def open_binary(view, path, limit=MAX_BINARY):
    """Reuse the V3 no-follow reader; hash in chunks and retain the same open fd."""
    parent = view.directory(str(PurePosixPath(path).parent))
    fd = None
    try:
        fd = os.open(
            PurePosixPath(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
        )
        before = os.fstat(fd)
        view.safe(before, path=path)
        if not before.st_mode & 0o111 or before.st_size > limit:
            raise IdentityError("binary_type_or_size_invalid")
        if os.pread(fd, 4, 0) != b"\x7fELF":
            raise IdentityError("ordinary_elf_binary_required")
        digest, total = hashlib.sha256(), 0
        while block := os.read(fd, 65536):
            view.budget()
            total += len(block)
            if total > limit:
                raise IdentityError("binary_size_limit")
            digest.update(block)
        current = os.stat(PurePosixPath(path).name, dir_fd=parent, follow_symlinks=False)
        if identity(before) != identity(os.fstat(fd)) or identity(before) != identity(current):
            raise IdentityError("binary_changed")
        return fd, before, digest.hexdigest()
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise
    finally:
        os.close(parent)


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


def version_metadata(fd):
    status, body, stderr, peak = capture_owned(
        ["/proc/self/fd/" + str(fd), "--config", "/dev/null", "version"], (fd,)
    )
    record = {
        "status": "unavailable",
        "exit": status,
        "version": None,
        "peak_rss_bytes": peak,
        "stderr_present": stderr,
        "raw_output_returned": False,
        "rss_limit_kind": "owned_child_polling_watchdog_not_kernel_cap",
    }
    if status == 0 and not stderr:
        try:
            first = body.decode("utf-8", errors="strict").splitlines()[0]
        except (UnicodeError, IndexError):
            return record
        if re.fullmatch(
            r"rclone v\d{1,3}\.\d{1,3}(?:\.\d{1,3})?(?:[-+][A-Za-z0-9._-]{1,40})?", first
        ):
            record.update(status="observed_version", version=first)
    return record


def config_metadata(text):
    """Selected routing only. Never decode token JSON or return private IDs."""
    result = {
        "alias": ALIAS,
        "status": "not_observed",
        "type": None,
        "drive_id_sha256": None,
        "drive_type": None,
        "region": None,
        "root_folder_id_sha256": None,
        "override_presence": {},
        "credential_values_returned": False,
        "token_fields_decoded": False,
        "private_ids_returned": False,
    }
    if text.startswith("RCLONE_ENCRYPT_V0:"):
        result["status"] = "encrypted_unread"
        return result
    selected, count, fields = False, 0, {}
    keys = {
        "type",
        "drive_id",
        "drive_type",
        "region",
        "root_folder_id",
        "auth_url",
        "token_url",
        "access_scopes",
        "client_id",
        "client_secret",
    }
    for line in text.splitlines():
        header = re.fullmatch(r"\s*\[([^\]\r\n]{1,64})\]\s*", line)
        if header:
            selected = header[1] == ALIAS
            count += selected
            continue
        if line.lstrip().startswith("["):
            result["status"] = "ambiguous"
            return result
        if not selected:
            continue
        key = re.match(r"\s*([a-z_]+)\s*=", line)
        if not key or key[1] not in keys:
            continue
        name = key[1]
        if name in fields:
            result["status"] = "ambiguous"
            return result
        value = line.split("=", 1)[1].strip()
        # Sensitive override values need only a presence boolean, never storage.
        fields[name] = (
            bool(value)
            if name in {"auth_url", "token_url", "access_scopes", "client_id", "client_secret"}
            else value
        )
    if count != 1:
        result["status"] = "ambiguous" if count else "absent_selected_alias"
        return result
    result["status"] = "observed_routing_metadata"
    result["type"] = "onedrive" if fields.get("type") == "onedrive" else "unsupported_or_unknown"
    result["drive_type"] = (
        fields.get("drive_type")
        if fields.get("drive_type") in {"personal", "business", "documentLibrary"}
        else "unknown"
    )
    result["region"] = (
        fields.get("region", "global")
        if fields.get("region", "global") in {"global", "us", "cn", "de"}
        else "unknown"
    )
    result["region_origin"] = "explicit" if "region" in fields else "rclone_default_global"
    for name in ("drive_id", "root_folder_id"):
        value = fields.get(name, "")
        if value and re.fullmatch(r"[A-Za-z0-9!._:#-]{1,256}", value):
            result[name + "_sha256"] = hashlib.sha256(value.encode()).hexdigest()
        result[name + "_present"] = bool(value)
    result["override_presence"] = {
        key: fields.get(key, False)
        for key in ("auth_url", "token_url", "access_scopes", "client_id", "client_secret")
    }
    return result


def collect(view, config_view=None):
    result = {
        "schema": SCHEMA,
        "status": "partial_observation",
        "coverage": "unknown",
        "intended_instance_id": "lhins-aj1j9uqu",
        "instance_identity_observed": False,
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "candidate_order": list(CANDIDATES),
        "candidate_selection_is_effective_job_path": False,
        "binaries": [],
        "selected_binary": None,
        "config": {"path": CONFIG, "status": "unavailable"},
        "scope": {
            "account_calls": False,
            "remote_authentication": False,
            "config_mutation": False,
            "dump_or_cron_read": False,
            "new_cgroup_unit_or_security_changes": False,
            "upload": "preserved",
            "token_values_returned": False,
        },
    }
    for path in CANDIDATES:
        item = {"path": path, "status": "absent"}
        fd = None
        try:
            fd, before, digest = open_binary(view, path)
            item.update(
                status="observed_binary",
                uid=before.st_uid,
                gid=before.st_gid,
                mode=format(stat.S_IMODE(before.st_mode), "04o"),
                links=before.st_nlink,
                bytes=before.st_size,
                sha256=digest,
            )
            if result["selected_binary"] is None:
                result["selected_binary"] = path
                try:
                    item["version"] = version_metadata(fd)
                except IdentityError as error:
                    fatal_optional(error)
                    item["version"] = {"status": "unavailable", "error": str(error)}
                if identity(before) != identity(os.fstat(fd)) or identity(before) != identity(
                    view.info(path)
                ):
                    item.update(status="changed_during_observation", sha256=None, version=None)
        except FileNotFoundError:
            if fd is not None:
                item.update(status="disappeared_during_observation", sha256=None, version=None)
        except IdentityError as error:
            fatal_optional(error)
            item.update(status="unavailable", error=str(error))
            if result["selected_binary"] is None:
                # Never silently execute a lower-priority candidate past a present unsafe one.
                result["selected_binary"] = "blocked_first_present_candidate"
        except Exception as error:
            fatal_optional(error)
            item.update(status="unsafe_or_unavailable")
            if fd is not None:
                item.update(sha256=None, version=None)
            if result["selected_binary"] is None:
                result["selected_binary"] = "blocked_first_present_candidate"
        finally:
            if fd is not None:
                os.close(fd)
        result["binaries"].append(item)
    result["config"] = collect_config(config_view or view)
    return result


def preflight(module):
    if entry_error():
        raise IdentityError(entry_error())
    seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
    for path in (__file__, sys.argv[1]):
        fd = int(path.rsplit("/", 1)[1])
        if fcntl.fcntl(fd, fcntl.F_GET_SEALS) & seals != seals:
            raise IdentityError("sealed_console_launch_required")
    meta_fd = int(sys.argv[1].rsplit("/", 1)[1])
    signature = json.loads(os.pread(meta_fd, 513, 0))
    if (
        not isinstance(signature, list)
        or len(signature) != 9
        or any(type(x) is not int or x < 0 for x in signature)
    ):
        raise IdentityError("upload_identity_invalid")
    if (
        signature[2] not in {0, 1000}
        or signature[4] & 0o022
        or signature[5] != 1
        or not stat.S_ISREG(signature[4])
    ):
        raise IdentityError("upload_identity_invalid")
    if not -30 * 10**9 <= time.time_ns() - signature[8] <= 600 * 10**9:
        raise IdentityError("fresh_upload_required")
    root = module["LocalView"](seconds=25)
    for path, expected in PINS.items():
        fd, _info, digest = open_binary(root, path, 16 * 1024 * 1024)
        os.close(fd)
        if digest != expected:
            raise IdentityError("host_binary_drift")
    with open("/proc/1/comm", encoding="ascii") as handle:
        if handle.read(256).strip() != "systemd":
            raise IdentityError("host_namespace_required")
    home = root.directory("/home")
    try:
        info = os.stat("ubuntu", dir_fd=home, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 1000 or info.st_mode & 0o022:
            raise IdentityError("ubuntu_home_identity_drift")
    finally:
        os.close(home)
    view = module["LocalView"](owners=(0, 1000), seconds=25)
    tmp = os.open("/tmp", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(tmp).st_uid != 0 or not os.fstat(tmp).st_mode & stat.S_ISVTX:
            raise IdentityError("trusted_sticky_tmp_required")
        info = os.stat(PurePosixPath(UPLOAD).name, dir_fd=tmp, follow_symlinks=False)
        if list(identity(info)) != signature:
            raise IdentityError("upload_changed")
    finally:
        os.close(tmp)
    return root, view


def main():
    def interrupted(_signum, _frame):
        raise IdentityError("local_identity_deadline_or_interruption")

    record = {"schema": SCHEMA, "status": "blocked", "error": "local_identity_unavailable"}
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        resource.setrlimit(resource.RLIMIT_NOFILE, (48, 48))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGALRM, interrupted)
        signal.setitimer(signal.ITIMER_REAL, 25)
        module = support()
        root, view = preflight(module)
        # Code candidates use root ownership; config ancestors permit the observed ubuntu UID.
        record = collect(root, view)
        record["helper_sha256"] = hashlib.sha256(
            os.pread(int(__file__.rsplit("/", 1)[1]), 65537, 0)
        ).hexdigest()
        record["frozen_reader_sha256"] = SUPPORT_SHA256
        with open("/proc/meminfo", encoding="ascii") as handle:
            available = re.search(r"^MemAvailable:\s+(\d+) kB$", handle.read(16384), re.M)
        record["mem_available_bytes"] = int(available[1]) * 1024 if available else None
        record["mem_available_is_observed_without_new_floor"] = True
        record["helper_peak_rss_bytes"] = (
            int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
        )
        record["go_address_space_limit_added"] = False
        record["inherited_address_space_limit_bytes"] = resource.getrlimit(resource.RLIMIT_AS)[0]
    except IdentityError as error:
        record = {"schema": SCHEMA, "status": "blocked", "error": str(error)}
    except Exception:
        record.update(status="blocked", error="local_identity_unavailable")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    rendered = json.dumps(record, separators=(",", ":")) + "\n"
    if len(rendered.encode()) > MAX_OUTPUT:
        record = {"schema": SCHEMA, "status": "blocked", "error": "sanitized_output_limit"}
        rendered = json.dumps(record) + "\n"
    sys.stdout.write(rendered)
    return 0 if record["status"] == "partial_observation" else 1


def collect_config(view):
    """Read exactly the one observed config without re-running a binary check."""
    result = {"path": CONFIG, "status": "unavailable"}
    try:
        before = view.info(CONFIG, private=True)
        text = view.read(CONFIG, 65536, private=True)
        if identity(before) != identity(view.info(CONFIG, private=True)):
            raise IdentityError("config_changed")
        result = {
            "path": CONFIG,
            "uid": before.st_uid,
            "gid": before.st_gid,
            "mode": format(stat.S_IMODE(before.st_mode), "04o"),
            "links": before.st_nlink,
            "bounded_config_bytes_read": True,
            **config_metadata(text),
        }
    except FileNotFoundError:
        result["status"] = "absent"
    except Exception as error:
        fatal_optional(error)
        result["status"] = "unsafe_or_unavailable"
    return result


if __name__ == "__main__":
    raise SystemExit(main())

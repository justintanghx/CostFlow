"""Versioned owner-console packaging of the scoped local metadata probe v3.

The repository copy cannot execute. Offline packaging embeds exact source bytes;
only the checksum-bound sealed-memory launcher enters the fixed production path.
No server, cloud API, account, grant or durable installation is created here.
"""

import os
import sys


def entry_error():
    paths = (__file__, *sys.argv[1:])
    if len(sys.argv) != 2 or any(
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
import resource  # noqa: E402
import selectors  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

SCHEMA = "costflow.local_backup_metadata_delivery.v3"
PROBE_SHA256 = "1beb99571918d13d5e7f1c717c03f5e802857533eabe6f68596f53f1608d56ec"
PROBE_SIZE = 42429
# Offline packaging replaces this literal, preserving every original source byte.
PROBE_SOURCE = b""
UPLOAD_NAME = "costflow-backup-metadata-owner-v3-20261003.py"
UPLOAD = "/tmp/" + UPLOAD_NAME
DIRECTORY = "/run/costflow-backup-metadata-" + PROBE_SHA256
PINS = {
    "/usr/bin/python3.10": "45692c3da2492563eabf0a8f5dc18d20dc9c34ffe3a18202563e00bae684be91",
    "/usr/bin/env": "9b5a2c349d5f54684960e3282e56dadce404ce27bb136bd3b3f6bc18390d4d40",
    "/usr/bin/timeout": "0618e1ae490fafc2fa57664dae2f6f7c11f469f97e7083406f823d9083d43361",
}
ARGV = (
    "/usr/bin/env",
    "-i",
    "LANG=C",
    "LC_ALL=C",
    "/usr/bin/timeout",
    "--signal=TERM",
    "--kill-after=3s",
    "40s",
    "/usr/bin/python3.10",
    "-I",
    "-S",
    "-B",
    DIRECTORY + "/probe.py",
)
MAX_PACKAGE = 65536
MAX_PROBE_OUTPUT = 8192
MAX_RECEIPT = 12288
EMBEDDED_ERROR = None


class DeliveryError(Exception):
    """Fixed internal codes only; raw OS and child errors never cross stdout."""

    probe = None

    def __init__(self, code, info=None, owners=()):
        super().__init__(code)
        category = (
            "uploaded_source"
            if code.startswith(("upload", "fresh_"))
            else "ubuntu_home"
            if code.startswith("ubuntu_home")
            else "temporary_paths"
            if code.startswith(("temporary_", "trusted_sticky", "owned_"))
            else "runtime_binary"
            if code.startswith(("host_binary", "tool_", "untrusted_", "loader_"))
            else "fixed_delivery"
        )
        self.diagnostic = {
            "stage": "delivery",
            "path_category": category,
            "reason": code,
            "issue_id": "delivery." + category + "." + code,
        }
        if info is not None:
            self.diagnostic["observed"] = {
                "uid": int(info.st_uid),
                "gid": int(info.st_gid),
                "mode": format(stat.S_IMODE(info.st_mode), "04o"),
                "links": int(info.st_nlink),
                "type": "directory"
                if stat.S_ISDIR(info.st_mode)
                else "file"
                if stat.S_ISREG(info.st_mode)
                else "other",
            }
            self.diagnostic["allowed_uids"] = sorted(owners)[:2]


def fail(code, info=None, owners=()):
    raise DeliveryError(code, info, owners)


def identity(info):
    return [
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_gid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    ]


def directory_identity(info):
    return identity(info)[:5]


def sealed(fd):
    flags = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
    if fcntl.fcntl(fd, fcntl.F_GET_SEALS) & flags != flags:
        fail("sealed_console_launch_required")


def runtime_limits():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    resource.setrlimit(resource.RLIMIT_NOFILE, (48, 48))
    # Permit the one 30 KiB staged source; stdout has its separate smaller cap.
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PACKAGE, MAX_PACKAGE))


def probe_module():
    global EMBEDDED_ERROR
    if len(PROBE_SOURCE) != PROBE_SIZE or hashlib.sha256(PROBE_SOURCE).hexdigest() != PROBE_SHA256:
        fail("immutable_probe_mismatch")
    module = {"__name__": "costflow_immutable_probe", "__file__": DIRECTORY + "/probe.py"}
    exec(compile(PROBE_SOURCE, module["__file__"], "exec"), module)
    EMBEDDED_ERROR = module["ProbeError"]
    return module


def binary_hash(view, path):
    parent = view.directory(str(Path(path).parent))
    fd = None
    try:
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        before = os.fstat(fd)
        view.safe(before, path=path)
        if not before.st_mode & 0o111 or before.st_size > 16 * 1024 * 1024:
            fail("host_binary_invalid")
        digest, size = hashlib.sha256(), 0
        while chunk := os.read(fd, 65536):
            view.budget()
            size += len(chunk)
            if size > 16 * 1024 * 1024:
                fail("host_binary_invalid")
            digest.update(chunk)
        current = os.stat(Path(path).name, dir_fd=parent, follow_symlinks=False)
        if identity(before) != identity(os.fstat(fd)) or identity(before) != identity(current):
            fail("host_binary_changed")
        return digest.hexdigest()
    except OSError:
        fail("host_binary_unavailable")
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)


def preflight():
    error = entry_error()
    if error:
        fail(error)
    for fd in (int(__file__.rsplit("/", 1)[1]), int(sys.argv[1].rsplit("/", 1)[1])):
        sealed(fd)
    metadata_fd = int(sys.argv[1].rsplit("/", 1)[1])
    if os.fstat(metadata_fd).st_size > 512:
        fail("upload_identity_invalid")
    signature = json.loads(os.pread(metadata_fd, 513, 0))
    if (
        not isinstance(signature, list)
        or len(signature) != 9
        or any(type(value) is not int or value < 0 for value in signature)
    ):
        fail("upload_identity_invalid")
    module = probe_module()
    view = module["LocalView"](seconds=5)
    view.stage = "delivery_runtime"
    allowed = {"/usr/lib/python310.zip", "/usr/lib/python3.10", "/usr/lib/python3.10/lib-dynload"}
    if not set(sys.path) <= allowed:
        fail("untrusted_python_path")
    for loaded in tuple(sys.modules.values()):
        origin = getattr(loaded, "__file__", None)
        if origin and loaded is not sys.modules.get("__main__"):
            if not Path(origin).is_relative_to("/usr/lib/python3.10"):
                fail("untrusted_python_module")
            view.info(origin)
    if os.path.lexists("/etc/ld.so.preload"):
        fail("loader_review_required")
    for path, expected in PINS.items():
        view.stage = "delivery_binary"
        if binary_hash(view, path) != expected:
            fail("host_binary_drift")
    release = view.read("/usr/lib/os-release", 4096)
    if "\nID=ubuntu\n" not in "\n" + release or '\nVERSION_ID="22.04"\n' not in "\n" + release:
        fail("ubuntu_2204_required")
    with open("/proc/1/comm", encoding="ascii") as handle:
        if handle.read(256).strip() != "systemd":
            fail("host_namespace_required")
    if os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino:
        fail("host_namespace_required")
    with open("/proc/meminfo", encoding="ascii") as handle:
        available = [
            line.split()[1]
            for line in handle.read(16384).splitlines()
            if line.startswith("MemAvailable:")
        ]
    if len(available) != 1 or not available[0].isdigit() or int(available[0]) < 384 * 1024:
        fail("host_memory_insufficient")
    run = view.directory("/run")
    try:
        space = os.fstatvfs(run)
        if space.f_bavail * space.f_frsize < 1024 * 1024:
            fail("temporary_space_insufficient")
    finally:
        os.close(run)
    owners = {0}
    view.stage = "home_identity"
    try:
        home = view.directory("/home")
        try:
            info = os.stat("ubuntu", dir_fd=home, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022 or info.st_uid != 1000:
                fail("ubuntu_home_invalid", info, (1000,))
            owners.add(info.st_uid)
        finally:
            os.close(home)
    except FileNotFoundError:
        fail("ubuntu_home_unavailable")
    uploaded_info = os.stat_result(
        (
            signature[4],
            signature[1],
            signature[0],
            signature[5],
            signature[2],
            signature[3],
            signature[6],
            0,
            0,
            0,
        )
    )
    if signature[2] not in owners:
        fail("uploaded_file_owner_not_allowed", uploaded_info, owners)
    if signature[4] & 0o022:
        fail("uploaded_file_group_or_other_writable", uploaded_info, owners)
    if signature[5] != 1:
        fail("uploaded_file_link_count_invalid", uploaded_info, owners)
    if not stat.S_ISREG(signature[4]) or signature[6] > MAX_PACKAGE:
        fail("uploaded_file_invalid", uploaded_info, owners)
    age = time.time_ns() - signature[8]
    if not -30 * 10**9 <= age <= 600 * 10**9:
        fail("fresh_upload_required")
    return signature, view


class TemporaryFiles:
    """Retire root-private staging; preserve the owner-uploaded program."""

    def __init__(self, signature, view, root="/"):
        # Alternate root is a synthetic test API, never a CLI/environment option.
        self.signature, self.view, self.root = signature, view, Path(root)
        self.run_fd = self.directory_fd = self.tmp_fd = None
        self.directory_signature = self.probe_signature = None
        self.cleanup = {"probe": "not_created", "directory": "not_created", "upload": "preserved"}

    def stage(self):
        self.view.stage = "delivery_staging"
        self.run_fd = self.view.directory("/run")
        name = Path(DIRECTORY).name
        try:
            os.mkdir(name, 0o700, dir_fd=self.run_fd)
        except FileExistsError:
            fail("temporary_path_collision")
        self.directory_signature = directory_identity(
            os.stat(name, dir_fd=self.run_fd, follow_symlinks=False)
        )
        self.cleanup["directory"] = "pending"
        self.directory_fd = os.open(
            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.run_fd
        )
        if directory_identity(os.fstat(self.directory_fd)) != self.directory_signature:
            fail("temporary_directory_changed")
        fd = os.open(
            "probe.py",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o400,
            dir_fd=self.directory_fd,
        )
        try:
            self.probe_signature = identity(os.fstat(fd))
            self.cleanup["probe"] = "pending"
            data = memoryview(PROBE_SOURCE)
            while data:
                size = os.write(fd, data)
                if size <= 0:
                    fail("temporary_write_failed")
                data = data[size:]
                self.probe_signature = identity(os.fstat(fd))
        finally:
            os.close(fd)
        # Check the fresh uploaded pathname, but preserve it. Stat then unlink
        # cannot guarantee exact-inode deletion against a same-UID replacement.
        # One execution is an owner approval constraint, not a technical lock.
        self.tmp_fd = os.open(str(self.root / "tmp"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        tmp = os.fstat(self.tmp_fd)
        if tmp.st_uid not in self.view.owners or not tmp.st_mode & stat.S_ISVTX:
            fail("trusted_sticky_tmp_required", tmp, self.view.owners)
        current = os.stat(UPLOAD_NAME, dir_fd=self.tmp_fd, follow_symlinks=False)
        if identity(current) != self.signature:
            fail("uploaded_file_changed")
        self.cleanup["upload"] = "preserved_fresh_upload"

    def retire(self):
        try:
            if self.directory_signature is not None:
                current = os.stat(Path(DIRECTORY).name, dir_fd=self.run_fd, follow_symlinks=False)
                if directory_identity(current) != self.directory_signature:
                    fail("temporary_directory_changed")
            if self.probe_signature is not None:
                current = os.stat("probe.py", dir_fd=self.directory_fd, follow_symlinks=False)
                if identity(current) != self.probe_signature:
                    fail("temporary_probe_changed")
                os.unlink("probe.py", dir_fd=self.directory_fd)
                self.cleanup["probe"] = "removed_owned_file"
            if self.directory_signature is not None:
                os.rmdir(Path(DIRECTORY).name, dir_fd=self.run_fd)
                self.cleanup["directory"] = "removed_owned_directory"
        except Exception:
            return False
        finally:
            for fd in (self.tmp_fd, self.directory_fd, self.run_fd):
                if fd is not None:
                    os.close(fd)
        return True


def stop_child(child):
    if child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    child.wait(timeout=2)


def run_probe():
    child = subprocess.Popen(
        ARGV,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={},
        cwd="/",
        start_new_session=True,
    )
    streams = selectors.DefaultSelector()
    data = {"out": bytearray(), "err": bytearray()}
    deadline = time.monotonic() + 45
    try:
        for stream, name in ((child.stdout, "out"), (child.stderr, "err")):
            streams.register(stream, selectors.EVENT_READ, name)
        while streams.get_map():
            if time.monotonic() >= deadline:
                fail("probe_deadline_exceeded")
            for key, _event in streams.select(min(0.2, deadline - time.monotonic())):
                block = os.read(key.fileobj.fileno(), 1024)
                if not block:
                    streams.unregister(key.fileobj)
                    continue
                data[key.data].extend(block)
                if len(data[key.data]) > (MAX_PROBE_OUTPUT if key.data == "out" else 1024):
                    fail("probe_output_limit")
        status = child.wait(timeout=max(0.01, deadline - time.monotonic()))
        if data["err"]:
            fail("probe_stderr_blocked")
        try:
            record = json.loads(data["out"])
        except (ValueError, UnicodeError):
            fail("probe_receipt_invalid")
        if (
            not isinstance(record, dict)
            or record.get("schema") != "costflow.local_backup_metadata.v3"
            or record.get("status") not in {"partial_observation", "blocked"}
        ):
            fail("probe_receipt_invalid")
        if status != 0 or record["status"] != "partial_observation":
            error = DeliveryError("local_probe_blocked")
            error.probe = record
            raise error
        return record
    finally:
        streams.close()
        stop_child(child)
        child.stdout.close()
        child.stderr.close()


def main():
    temporary = None
    record = {
        "schema": SCHEMA,
        "status": "blocked",
        "error": "delivery_unavailable",
        "diagnostic": DeliveryError("delivery_unavailable").diagnostic,
        "probe_sha256": PROBE_SHA256,
        "probe": None,
        "cleanup": {"probe": "not_created", "directory": "not_created", "upload": "preserved"},
    }

    def interrupted(_signum, _frame):
        fail("delivery_deadline_or_interruption")

    try:
        runtime_limits()
        os.umask(0o077)
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGALRM, interrupted)
        signal.setitimer(signal.ITIMER_REAL, 50)
        signature, view = preflight()
        temporary = TemporaryFiles(signature, view)
        temporary.stage()
        record["probe"] = run_probe()
        record.update(status="partial_observation", error=None)
        record.pop("diagnostic", None)
    except DeliveryError as error:
        record["error"] = str(error)
        record["diagnostic"] = error.diagnostic
        record["probe"] = error.probe
    except Exception as error:
        if EMBEDDED_ERROR is not None and isinstance(error, EMBEDDED_ERROR):
            record.update(error=str(error), diagnostic=error.diagnostic)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if temporary is not None:
            if not temporary.retire():
                error = DeliveryError("owned_temporary_cleanup_incomplete")
                record.update(status="blocked", error=str(error), diagnostic=error.diagnostic)
            record["cleanup"] = temporary.cleanup
    rendered = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n"
    if len(rendered.encode()) > MAX_RECEIPT:
        rendered = (
            '{"schema":"' + SCHEMA + '","status":"blocked","error":"delivery_output_limit"}\n'
        )
        record["status"] = "blocked"
    sys.stdout.write(rendered)
    return 0 if record["status"] == "partial_observation" else 1


def package(source, template):
    """Offline, deterministic bytes only; this function performs no file access."""
    if len(source) != PROBE_SIZE or hashlib.sha256(source).hexdigest() != PROBE_SHA256:
        fail("immutable_probe_mismatch")
    marker = b'\nPROBE_SOURCE = b""\n'
    if template.count(marker) != 1:
        fail("delivery_template_invalid")
    result = template.replace(marker, b"\nPROBE_SOURCE = " + repr(source).encode("ascii") + b"\n")
    if len(result) > MAX_PACKAGE:
        fail("delivery_package_limit")
    compile(result, UPLOAD_NAME, "exec")
    return result


def launcher(source):
    """Offline fixed command, with checksum and file size filled automatically."""
    if len(source) > MAX_PACKAGE:
        fail("delivery_package_limit")
    digest = hashlib.sha256(source).hexdigest()
    return (
        "sudo -n /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM --kill-after=3s 55s /usr/bin/python3.10 -I -S -B - <<'CF_LOCAL'\n"
        "import os,stat,hashlib,fcntl,json\n"
        "try:\n"
        f" f=os.open('{UPLOAD}',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK);s=os.fstat(f);b=os.read(f,65537);t=os.fstat(f);os.close(f)\n"
        " def ident(x):return [x.st_dev,x.st_ino,x.st_uid,x.st_gid,x.st_mode,x.st_nlink,x.st_size,x.st_mtime_ns,x.st_ctime_ns]\n"
        f" assert stat.S_ISREG(s.st_mode) and s.st_nlink==1 and not s.st_mode&18 and s.st_size=={len(source)} and ident(s)==ident(t) and len(b)=={len(source)} and hashlib.sha256(b).hexdigest()=='{digest}'\n"
        " ids=[]\n"
        " for payload in (b,json.dumps(ident(s)).encode()):\n"
        "  d=os.memfd_create('cf-local',os.MFD_ALLOW_SEALING);assert os.write(d,payload)==len(payload);fcntl.fcntl(d,fcntl.F_ADD_SEALS,fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL);os.set_inheritable(d,True);ids.append('/proc/self/fd/'+str(d))\n"
        " for k in os.listdir('/proc/self/fd'):\n"
        "  n=int(k)\n"
        "  if n>2 and '/proc/self/fd/'+k not in ids:\n"
        "   try:os.close(n)\n"
        "   except OSError:pass\n"
        " os.execve('/usr/bin/python3.10',['/usr/bin/python3.10','-I','-S','-B',*ids],{'LANG':'C','LC_ALL':'C'})\n"
        "except Exception:\n"
        " print(json.dumps({'status':'blocked','error':'upload_or_sealed_launch_invalid','diagnostic':{'stage':'launcher','path_category':'uploaded_source','observed':{'uid':s.st_uid,'gid':s.st_gid,'mode':format(stat.S_IMODE(s.st_mode),'04o')} if 's' in locals() else None}}));raise SystemExit(1)\n"
        "CF_LOCAL\n"
    ).encode("ascii")


if __name__ == "__main__":
    raise SystemExit(main())

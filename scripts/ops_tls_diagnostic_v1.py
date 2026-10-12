"""Owner-installed fixed TLS report; repository execution is refused."""

import sys

ENTRY = "/usr/local/libexec/costflow/tls-diagnostic-v1.py"
SCHEMA = "costflow.tls_diagnostic_report.v1"


def startup_error():
    if sys.argv != [ENTRY] or __file__ != ENTRY:
        return "FixedEntryRequired"
    if (sys.platform != "linux" or sys.version_info[:2] != (3, 10)
            or sys.executable != "/usr/bin/python3.10"
            or not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode)):
        return "HostRuntimeRequired"
    return None


def startup_block(code):
    sys.stdout.write('{"schema":"' + SCHEMA + '","status":"blocked","error":"' + code + '"}\n')
    raise SystemExit(1)


if __name__ == "__main__":
    code = startup_error()
    if code:
        startup_block(code)

import os  # noqa: E402

if __name__ == "__main__":
    if os.getuid() != 0 or os.geteuid() != 0:
        startup_block("RootHostRequired")
    if any(k.startswith(("LD_", "PYTHON")) or k in {"BASH_ENV", "ENV"} for k in os.environ):
        startup_block("UnsafeStartupEnvironment")
    os.environ.clear()
    os.chdir("/")

import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

INSTANCE = "lhins-aj1j9uqu"
LIBRARY = Path("/usr/local/libexec/costflow/tls-diagnostic-v1.inventory.py")
APPROVAL = Path("/etc/costflow-tls-diagnostic-v1/approval.json")
LIMIT = 8192
SECONDS = 30


class Blocked(Exception):
    pass


def trusted(path):
    for item in reversed((path, *path.parents)):
        value = item.lstat()
        if (value.st_uid != 0 or value.st_mode & 0o022 or stat.S_ISLNK(value.st_mode)
                or not (stat.S_ISREG(value.st_mode) if item == path else stat.S_ISDIR(value.st_mode))):
            raise Blocked("UntrustedPath")


def digest(path):
    if path.stat().st_size > 134217728:
        raise Blocked("InputBound")
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1048576):
            result.update(chunk)
    return result.hexdigest()


def unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise Blocked("ApprovalRejected")
        result[key] = value
    return result


def prepare():
    code = startup_error()
    if code or os.getuid() != 0 or os.geteuid() != 0:
        raise Blocked(code or "RootHostRequired")
    os.environ.clear()
    os.chdir("/")
    for path in (Path(ENTRY), APPROVAL, LIBRARY, Path("/usr/bin/python3.10")):
        trusted(path)
    with APPROVAL.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise Blocked("InputBound")
    approval = json.loads(raw, object_pairs_hook=unique)
    keys = {"schema", "enabled", "instance_id", "helper_sha256", "inventory_sha256",
            "python_sha256", "openssl_sha256", "systemctl_sha256", "report_uid", "report_gid"}
    if (type(approval) is not dict or set(approval) != keys
            or approval["schema"] != "costflow.tls_diagnostic_approval.v1"
            or approval["enabled"] is not True or approval["instance_id"] != INSTANCE):
        raise Blocked("ApprovalRejected")
    for field in ("report_uid", "report_gid"):
        if type(approval[field]) is not int or not 0 < approval[field] < 65534:
            raise Blocked("UnprivilegedIdentityRequired")
    for field, path in (("helper", Path(ENTRY)), ("inventory", LIBRARY),
                        ("python", Path("/usr/bin/python3.10")),
                        ("openssl", Path("/usr/bin/openssl")), ("systemctl", Path("/usr/bin/systemctl"))):
        trusted(path)
        if type(approval[field + "_sha256"]) is not str or digest(path) != approval[field + "_sha256"]:
            raise Blocked("HashMismatch")
    spec = importlib.util.spec_from_file_location("costflow_tls_v1_inventory", LIBRARY)
    library = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = library
    spec.loader.exec_module(library)
    for module in tuple(sys.modules.values()):
        origin = getattr(module, "__file__", None)
        if origin and module not in (sys.modules.get("__main__"), library):
            path = Path(origin)
            if not path.is_relative_to("/usr/lib/python3.10"):
                raise Blocked("UntrustedPythonModule")
            trusted(path)
    if not set(sys.path) <= {"/usr/lib/python310.zip", "/usr/lib/python3.10", "/usr/lib/python3.10/lib-dynload"}:
        raise Blocked("UntrustedPythonPath")
    release = library._read(Path("/usr/lib/os-release"), 4096)
    if 'ID=ubuntu\n' not in release or 'VERSION_ID="22.04"\n' not in release:
        raise Blocked("Ubuntu2204Required")
    if (library._read(Path("/proc/1/comm"), 256).strip() != "systemd"
            or os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino):
        raise Blocked("HostNamespaceRequired")
    return approval, library


def collect():
    deadline = time.monotonic() + SECONDS
    approval, library = prepare()
    raw = library._tls_raw(deadline)
    library._drop_privileges(approval)
    tls = library._tls_extension(raw)
    if time.monotonic() > deadline:
        raise Blocked("Deadline")
    return {
        "schema": SCHEMA, "status": "observed", "instance_id": INSTANCE,
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),  # noqa: UP017 -- host 3.10
        "helper_sha256": approval["helper_sha256"], "inventory_sha256": approval["inventory_sha256"],
        "tls": tls,
    }


def main():
    def expired(*_):
        raise Blocked("Deadline")

    try:
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, SECONDS)
        value = collect()
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n"
        if len(text.encode("ascii")) > LIMIT:
            raise Blocked("OutputBound")
    except Exception:
        # No raw loader, file, subprocess, certificate, unit or exception text.
        print(json.dumps({"schema": SCHEMA, "status": "blocked", "error": "TLSReportBlocked"}))
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

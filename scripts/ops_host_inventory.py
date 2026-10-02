"""Fixed, read-only Ubuntu host inventory; deployment prerequisites are in
docs/READ_ONLY_HOST_INVENTORY.md. No arguments, environment configuration,
remote APIs, SQL, shell, installation or permission-changing operations.

Run ONLY through the separately approved owner-controlled isolated launcher.
This repository copy deliberately cannot run as the installed privileged tool.
"""

import sys

ENTRY = "/usr/local/libexec/costflow/host-inventory.py"
SCHEMA = "costflow.read_only_host_inventory.v1"


def _interpreter_error():
    # Only builtin sys is imported before checking interpreter isolation.
    if sys.argv != [ENTRY] or __file__ != ENTRY:
        return "fixed_entry_required"
    if sys.platform != "linux":
        return "root_host_required"
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        return "isolated_interpreter_required"
    if sys.version_info[:2] != (3, 10) or sys.executable != "/usr/bin/python3.10":
        return "ubuntu_python_required"
    return None


def _block_startup(code):
    # Fixed internal codes only; do not import JSON before the safe boundary.
    sys.stdout.write('{"schema":"' + SCHEMA + '","status":"blocked","error":"' + code + '"}\n')
    raise SystemExit(1)


if __name__ == "__main__":
    _startup_error = _interpreter_error()
    if _startup_error:
        _block_startup(_startup_error)

import os  # noqa: E402


def _entry_error():
    error = _interpreter_error()
    if error:
        return error
    if os.getuid() != 0 or os.geteuid() != 0:
        return "root_host_required"
    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):
        return "unsafe_startup_environment"
    return None


if __name__ == "__main__":
    _startup_error = _entry_error()
    if _startup_error is None:
        try:
            os.environ.clear()
            os.chdir("/")
        except Exception:
            _startup_error = "bootstrap_failed"
    if _startup_error is not None:
        _block_startup(_startup_error)

# Deliberately import after the direct-execution bootstrap above.
import hashlib  # noqa: E402
import ipaddress  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import selectors  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

SCRIPT = Path(ENTRY)
APPROVAL = Path("/etc/costflow-host-inventory/approval.json")
CONFIG = Path("/etc/costflow-host-inventory/docker")
PYTHON = Path("/usr/bin/python3.10")
DOCKER = Path("/usr/bin/docker")
SOCKET = Path("/run/docker.sock")
CONTAINERS = (
    "costflow-projection-job-executor",
    "costflow-diagnostics-retention",
    "costflow-business-api",
    "costflow-admin",
    "ai-gateway",
    "supabase-auth",
    "supabase-kong",
    "supabase-rest",
    "supabase-pooler",
    "supabase-db",
)
MAX_COMMAND_BYTES = 65536
MAX_OUTPUT_BYTES = 65536
COMMAND_TIMEOUT = 8.0
TOTAL_TIMEOUT = 40.0
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,511}\Z")
INSPECT = (
    '{"name":{{json .Name}},"image":{{json .Config.Image}},'
    '"status":{{json .State.Status}},"ports":{{json .NetworkSettings.Ports}},'
    '"mounts":[{{range $i,$m := .Mounts}}{{if $i}},{{end}}'
    '{"type":{{json $m.Type}},"source":{{json $m.Source}},'
    '"target":{{json $m.Destination}},"rw":{{json $m.RW}}}{{end}}]}'
)
BASE = (str(DOCKER), "--config", str(CONFIG), "--host", "unix:///run/docker.sock")
COMMANDS = {
    "version": (
        *BASE,
        "version",
        "--format",
        '{"client":{{json .Client.Version}},"server":{{json .Server.Version}}}',
    ),
    "names": (*BASE, "container", "ls", "--all", "--format", "{{json .Names}}"),
    "inspect": (*BASE, "container", "inspect", "--format", INSPECT, *CONTAINERS),
    "stats": (
        *BASE,
        "container",
        "stats",
        "--all",
        "--no-stream",
        "--format",
        '{"name":{{json .Name}},"cpu":{{json .CPUPerc}},"memory":{{json .MemUsage}}}',
        *CONTAINERS,
    ),
}


class InventoryError(Exception):
    """Only fixed codes may cross the stdout boundary."""


def _fail(code: str) -> None:
    raise InventoryError(code)


def _trusted(path: Path, kind: str = "file") -> os.stat_result:
    """No symlinks or non-root/group-writable ancestors at privileged paths."""
    if not path.is_absolute():
        _fail("untrusted_path")
    for item in reversed((path, *path.parents)):
        info = item.lstat()
        leaf = item == path
        expected = {"file": stat.S_ISREG, "directory": stat.S_ISDIR, "socket": stat.S_ISSOCK}
        if info.st_uid != 0 or stat.S_ISLNK(info.st_mode):
            _fail("untrusted_path")
        if not leaf or kind != "socket":
            if info.st_mode & 0o022:
                _fail("writable_path")
        elif stat.S_IMODE(info.st_mode) != 0o660:
            _fail("unsafe_socket_mode")
        if not (expected[kind] if leaf else stat.S_ISDIR)(info.st_mode):
            _fail("wrong_path_type")
    return info


def _read(path: Path, limit: int = 262144) -> str:
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        _fail("input_limit")
    return data.decode("utf-8", errors="strict")


def _hash(path: Path) -> str:
    if path.stat().st_size > 134217728:
        _fail("binary_limit")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1048576):
            size += len(chunk)
            if size > 134217728:
                _fail("binary_limit")
            digest.update(chunk)
    return digest.hexdigest()


def _json(text: str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                _fail("duplicate_field")
            result[key] = value
        return result

    return json.loads(
        text, object_pairs_hook=unique, parse_constant=lambda _: _fail("invalid_number")
    )


def _keys(value, expected: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        _fail("unknown_fields")
    return value


def preflight() -> str:
    """Validate fixed ownership/runtime/config requirements before any command."""
    error = _entry_error()
    if error:
        _fail(error)
    os.environ.clear()
    os.chdir("/")
    _trusted(SCRIPT)
    _trusted(APPROVAL)
    _trusted(PYTHON)
    docker = _trusted(DOCKER)
    if not docker.st_mode & 0o111:
        _fail("docker_not_executable")
    _trusted(CONFIG, "directory")
    if stat.S_IMODE(CONFIG.stat().st_mode) != 0o700 or any(CONFIG.iterdir()):
        _fail("docker_config_not_empty")
    _trusted(SOCKET, "socket")
    allowed_library_paths = {
        "/usr/lib/python310.zip",
        "/usr/lib/python3.10",
        "/usr/lib/python3.10/lib-dynload",
    }
    if not set(sys.path) <= allowed_library_paths:
        _fail("untrusted_python_path")
    for module in tuple(sys.modules.values()):
        origin = getattr(module, "__file__", None)
        if origin and module is not sys.modules.get("__main__"):
            origin_path = Path(origin)
            if not origin_path.is_relative_to("/usr/lib/python3.10"):
                _fail("untrusted_python_module")
            _trusted(origin_path)
    os_release = Path("/usr/lib/os-release")
    _trusted(os_release)
    release = _read(os_release, 4096)
    if not re.search(r"^ID=ubuntu$", release, re.M) or not re.search(
        r'^VERSION_ID="22\.04"$', release, re.M
    ):
        _fail("ubuntu_2204_required")
    if _read(Path("/proc/1/comm"), 256).strip() != "systemd" or (
        os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino
    ):
        _fail("host_namespace_required")
    approval = _keys(
        _json(_read(APPROVAL, 4096)), {"schema", "script_sha256", "python_sha256", "docker_sha256"}
    )
    if approval["schema"] != "costflow.host_inventory_owner_approval.v1":
        _fail("owner_approval_required")
    for label, path in (("script", SCRIPT), ("python", PYTHON), ("docker", DOCKER)):
        expected = approval[label + "_sha256"]
        if (
            not isinstance(expected, str)
            or HEX64.fullmatch(expected) is None
            or _hash(path) != expected
        ):
            _fail("owner_hash_mismatch")
    return approval["script_sha256"]


def _run_fixed(key: str, deadline: float) -> str:
    if key not in COMMANDS:
        _fail("command_not_allowed")
    expires = min(deadline, time.monotonic() + COMMAND_TIMEOUT)
    if expires <= time.monotonic():
        _fail("time_limit")
    # No inherited HOME/DOCKER_*/PATH/proxy/netrc config; no shell or CLI plugins.
    process = subprocess.Popen(
        COMMANDS[key],
        cwd="/",
        env={"LANG": "C", "LC_ALL": "C"},
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    try:
        data = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = expires - time.monotonic()
                if remaining <= 0:
                    _fail("command_timeout")
                for event, _ in selector.select(remaining):
                    chunk = os.read(event.fileobj.fileno(), 4096)
                    if not chunk:
                        selector.unregister(event.fileobj)
                    else:
                        data.extend(chunk)
                        if len(data) > MAX_COMMAND_BYTES:
                            _fail("command_output_limit")
        remaining = expires - time.monotonic()
        if remaining <= 0:
            _fail("command_timeout")
        if process.wait(timeout=remaining) != 0:
            _fail("command_failed")
    except BaseException:
        process.kill()  # Only this routine's owned CLI child; never a container.
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass  # The separately approved hard-timeout launcher is the final bound.
        raise
    finally:
        process.stdout.close()
    return data.decode("utf-8", errors="strict")


def _rows(text: str) -> list:
    return [_json(line) for line in text.splitlines() if line.strip()]


def _container_rows(text: str, fields: set[str]) -> dict:
    rows = {}
    for value in _rows(text):
        row = _keys(value, fields)
        name = row["name"]
        if not isinstance(name, str):
            _fail("invalid_container")
        name = name.removeprefix("/")
        if name not in CONTAINERS or name in rows:
            _fail("unexpected_container")
        rows[name] = row
    if set(rows) != set(CONTAINERS):
        _fail("container_set_changed")
    return rows


def _number(text: str, maximum: float = 1e12) -> float:
    if not isinstance(text, str) or re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?", text) is None:
        _fail("invalid_number")
    result = float(text)
    if result > maximum:
        _fail("invalid_number")
    return result


def _memory_bytes(text: str) -> int:
    if not isinstance(text, str):
        _fail("invalid_memory")
    match = re.fullmatch(
        r"(\d{1,12}(?:\.\d{1,6})?)(B|kB|KB|KiB|MB|MiB|GB|GiB|TB|TiB)", text.strip()
    )
    if match is None:
        _fail("invalid_memory")
    units = {
        "B": 1,
        "kB": 1000,
        "KB": 1000,
        "KiB": 1024,
        "MB": 1000**2,
        "MiB": 1024**2,
        "GB": 1000**3,
        "GiB": 1024**3,
        "TB": 1000**4,
        "TiB": 1024**4,
    }
    return int(_number(match[1]) * units[match[2]])


def _mounts(values) -> list:
    if not isinstance(values, list) or len(values) > 32:
        _fail("invalid_mounts")
    result = []
    for value in values:
        row = _keys(value, {"type", "source", "target", "rw"})
        if row["type"] not in {"bind", "volume", "tmpfs"} or type(row["rw"]) is not bool:
            _fail("invalid_mounts")
        for key in ("source", "target"):
            path = row[key]
            if (
                not isinstance(path, str)
                or len(path) > 2048
                or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in path)
            ):
                _fail("invalid_mounts")
            if not path.startswith("/") and not (
                key == "source" and row["type"] == "tmpfs" and path == ""
            ):
                _fail("invalid_mounts")
        result.append(row)
    return result


def _ports(values) -> list:
    if values is None:
        return []
    if not isinstance(values, dict) or len(values) > 128:
        _fail("invalid_ports")
    result = []
    for port, bindings in values.items():
        if not isinstance(port, str):
            _fail("invalid_ports")
        match = re.fullmatch(r"(\d{1,5})/(tcp|udp|sctp)", port)
        if match is None or not 0 < int(match[1]) <= 65535:
            _fail("invalid_ports")
        if bindings is None:
            continue
        if not isinstance(bindings, list) or len(bindings) > 8:
            _fail("invalid_ports")
        for item in bindings:
            row = _keys(item, {"HostIp", "HostPort"})
            if (
                not isinstance(row["HostIp"], str)
                or not isinstance(row["HostPort"], str)
                or re.fullmatch(r"\d{1,5}", row["HostPort"]) is None
            ):
                _fail("invalid_ports")
            address = str(ipaddress.ip_address(row["HostIp"]))
            host_port = int(row["HostPort"])
            if not 0 < host_port <= 65535:
                _fail("invalid_ports")
            result.append(
                {
                    "protocol": match[2],
                    "container_port": int(match[1]),
                    "host_address": address,
                    "host_port": host_port,
                }
            )
    return result


def _cpu() -> tuple[list[int], int]:
    lines = _read(Path("/proc/stat")).splitlines()
    counters = [int(item) for item in lines[0].split()[1:9]]
    if not lines[0].startswith("cpu ") or len(counters) != 8 or min(counters) < 0:
        _fail("invalid_cpu")
    return counters, sum(bool(re.match(r"^cpu\d+ ", line)) for line in lines)


def _host() -> dict:
    before, cpu_count = _cpu()
    time.sleep(1.0)
    after, count_after = _cpu()
    delta = [b - a for a, b in zip(before, after, strict=True)]
    if count_after != cpu_count or not cpu_count or min(delta) < 0 or sum(delta) <= 0:
        _fail("invalid_cpu")
    memory = {}
    wanted = {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}
    for line in _read(Path("/proc/meminfo")).splitlines():
        name, _, value = line.partition(":")
        if name in wanted:
            if re.fullmatch(r"\s*\d+ kB", value) is None or name in memory:
                _fail("invalid_host_memory")
            memory[name] = int(value.split()[0]) * 1024
    if set(memory) != wanted:
        _fail("invalid_host_memory")
    disk = os.statvfs("/")
    listening = set()
    for protocol in ("tcp", "tcp6", "udp", "udp6"):
        for line in _read(Path("/proc/net") / protocol).splitlines()[1:]:
            columns = line.split()
            if len(columns) < 4:
                _fail("invalid_listening_ports")
            if columns[3] != ("0A" if protocol.startswith("tcp") else "07"):
                continue
            raw, port = columns[1].split(":")
            encoded = bytes.fromhex(raw)
            encoded = b"".join(encoded[i : i + 4][::-1] for i in range(0, len(encoded), 4))
            address = str(ipaddress.ip_address(encoded))
            listening.add((protocol, address, int(port, 16)))
            if len(listening) > 128:
                _fail("listening_port_limit")
    return {
        "uptime_seconds": _number(_read(Path("/proc/uptime"), 256).split()[0]),
        "memory_bytes": memory,
        "root_disk_bytes": {
            "total": disk.f_blocks * disk.f_frsize,
            "available": disk.f_bavail * disk.f_frsize,
        },
        "cpu_count": cpu_count,
        "cpu_sample_seconds": 1,
        "cpu_percent": round(100 * (sum(delta) - delta[3] - delta[4]) / sum(delta), 3),
        "listening_ports": [
            {"protocol": p, "address": a, "port": n} for p, a, n in sorted(listening)
        ],
    }


def collect() -> dict:
    deadline = time.monotonic() + TOTAL_TIMEOUT
    script_sha256 = preflight()
    version = _keys(_json(_run_fixed("version", deadline)), {"client", "server"})
    if any(
        not isinstance(v, str) or re.fullmatch(r"26\.\d+\.\d+(?:[-+][A-Za-z0-9.]+)?", v) is None
        for v in version.values()
    ):
        _fail("docker_26_required")
    names = _rows(_run_fixed("names", deadline))
    if (
        len(names) != 10
        or any(not isinstance(n, str) for n in names)
        or set(names) != set(CONTAINERS)
    ):
        _fail("unexpected_container")
    inspect = _container_rows(
        _run_fixed("inspect", deadline), {"name", "image", "status", "ports", "mounts"}
    )
    stats = _container_rows(_run_fixed("stats", deadline), {"name", "cpu", "memory"})
    containers = []
    for name in CONTAINERS:
        row, sample = inspect[name], stats[name]
        if not isinstance(row["image"], str) or IMAGE.fullmatch(row["image"]) is None:
            _fail("invalid_image")
        if row["status"] not in {
            "created",
            "running",
            "paused",
            "restarting",
            "removing",
            "exited",
            "dead",
        }:
            _fail("invalid_status")
        if (
            not isinstance(sample["cpu"], str)
            or not sample["cpu"].endswith("%")
            or not isinstance(sample["memory"], str)
        ):
            _fail("invalid_stats")
        parts = sample["memory"].split(" / ")
        if len(parts) != 2:
            _fail("invalid_stats")
        containers.append(
            {
                "name": name,
                "image": row["image"],
                "status": row["status"],
                "ports": _ports(row["ports"]),
                "mounts": _mounts(row["mounts"]),
                "cpu_percent": _number(sample["cpu"][:-1], 10000),
                "memory_bytes": {"used": _memory_bytes(parts[0]), "limit": _memory_bytes(parts[1])},
            }
        )
    host = _host()
    if time.monotonic() > deadline:
        _fail("time_limit")
    return {
        "schema": SCHEMA,
        "status": "observed",
        "routine_sha256": script_sha256,
        "host": host,
        "containers": containers,
    }


def main() -> int:
    def timed_out(_signum, _frame):
        _fail("time_limit")

    try:
        signal.signal(signal.SIGALRM, timed_out)
        signal.setitimer(signal.ITIMER_REAL, TOTAL_TIMEOUT)
        result = collect()
        output = json.dumps(result, separators=(",", ":"), allow_nan=False)
        if len(output.encode("utf-8")) + 1 > MAX_OUTPUT_BYTES:
            _fail("output_limit")
    except InventoryError as exc:
        print(json.dumps({"schema": SCHEMA, "status": "blocked", "error": str(exc)}))
        return 1
    except Exception:
        print(json.dumps({"schema": SCHEMA, "status": "blocked", "error": "inventory_failed"}))
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

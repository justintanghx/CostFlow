"""Fixed, read-only Ubuntu host inventory; deployment prerequisites are in
docs/READ_ONLY_HOST_INVENTORY.md. No arguments, environment configuration,
remote APIs, SQL, shell, installation or permission-changing operations.

Run ONLY through the separately approved owner-controlled isolated launcher.
This repository copy deliberately cannot run as the installed privileged tool.
"""

import sys

ENTRY = "/usr/local/libexec/costflow/host-inventory.py"
SCHEMA = "costflow.read_only_host_inventory.v2"
INSTANCE = "lhins-aj1j9uqu"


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
import json  # noqa: E402
import re  # noqa: E402
import selectors  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

SCRIPT = Path(ENTRY)
APPROVAL = Path("/etc/costflow-host-inventory/approval.json")
METADATA = Path("/etc/costflow-host-inventory/recovery-metadata.json")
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
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
INSPECT = (
    '{"name":{{json .Name}},"image_id":{{json .Image}},'
    '"status":{{json .State.Status}},'
    '"health":{{if .State.Health}}{{json .State.Health.Status}}{{else}}"none"{{end}}}'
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

# Preparation only: the retained v2 collect()/main() never calls this extension.
# Monitor identities were owner-observed at 2026-10-12T04:28:36Z. Caller
# arguments, environment values and activation JSON cannot select other units.
TLS_SCHEMA = "costflow.tls_diagnostics.v1"
TLS_HOSTNAME = "api.costflowx.com"
TLS_CERTIFICATE = Path("/etc/nginx/ssl/api.costflowx.com/fullchain.pem")
TLS_OPENSSL = Path("/usr/bin/openssl")
TLS_SYSTEMCTL = Path("/usr/bin/systemctl")
TLS_MONITOR_TIMER = "costflow-tls-monitor.timer"
TLS_MONITOR_SERVICE = "costflow-tls-monitor.service"
TLS_MONITOR_SCRIPT = Path("/usr/local/sbin/costflow-tls-monitor")  # Identity only, never run/read.
TLS_MONITOR_UNITS = (TLS_MONITOR_TIMER, TLS_MONITOR_SERVICE)
TLS_MONITOR_BINDING_OBSERVED_AT = "2026-10-12T04:28:36Z"
TLS_MONITOR_EXPECTED_SCHEDULE = {"OnBootSec": "2min", "OnUnitActiveSec": "15min"}
TLS_PROPERTIES = (
    "Id", "Unit", "LoadState", "UnitFileState", "ActiveState", "SubState",
    "Result", "ExecMainStatus", "ExecMainStartTimestamp", "ExecMainExitTimestamp",
    "LastTriggerUSec",
)
TLS_COMMANDS = {
    "tls_certificate": (
        str(TLS_OPENSSL), "x509", "-in", str(TLS_CERTIFICATE), "-noout",
        "-startdate", "-enddate", "-sha256", "-fingerprint",
        "-checkhost", TLS_HOSTNAME,
    ),
    **{
        "tls_monitor_" + str(index): (
            str(TLS_SYSTEMCTL), "show", "--no-pager",
            "--property=" + ",".join(TLS_PROPERTIES), unit,
        )
        for index, unit in enumerate(TLS_MONITOR_UNITS)
    },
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


def preflight() -> dict:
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
    approval = _keys(_json(_read(APPROVAL, 4096)), {
        "schema", "enabled", "instance_id", "script_sha256", "python_sha256", "docker_sha256",
        "report_uid", "report_gid", "metadata_sha256",
    })
    if (approval["schema"] != "costflow.host_inventory_owner_approval.v2"
            or approval["enabled"] is not True or approval["instance_id"] != INSTANCE):
        _fail("owner_approval_required")
    for field in ("report_uid", "report_gid"):
        if type(approval[field]) is not int or not 0 < approval[field] < 65534:
            _fail("unprivileged_identity_required")
    if approval["metadata_sha256"] is not None and (
        not isinstance(approval["metadata_sha256"], str)
        or HEX64.fullmatch(approval["metadata_sha256"]) is None
    ):
        _fail("owner_hash_mismatch")
    for label, path in (("script", SCRIPT), ("python", PYTHON), ("docker", DOCKER)):
        expected = approval[label + "_sha256"]
        if (
            not isinstance(expected, str)
            or HEX64.fullmatch(expected) is None
            or _hash(path) != expected
        ):
            _fail("owner_hash_mismatch")
    return approval


def _metadata_bytes(approval: dict) -> str | None:
    """Only an owner-published, hash-bound metadata file; never a DB or dump."""
    if approval["metadata_sha256"] is None:
        return None
    _trusted(METADATA)
    raw = _read(METADATA, 8192)
    if hashlib.sha256(raw.encode("utf-8")).hexdigest() != approval["metadata_sha256"]:
        _fail("owner_hash_mismatch")
    return raw


def _drop_privileges(approval: dict) -> None:
    """End the privileged portion before host reads, parsing and serialization."""
    uid, gid = approval["report_uid"], approval["report_gid"]
    os.setgroups([])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid) or os.getgroups():
        _fail("privilege_drop_failed")
    capabilities = {}
    for line in _read(Path("/proc/self/status"), 8192).splitlines():
        key, _, value = line.partition(":")
        if key in {"CapInh", "CapPrm", "CapEff", "CapAmb"}:
            if key in capabilities or re.fullmatch(r"\s*[0-9a-fA-F]{16}", value) is None:
                _fail("privilege_drop_failed")
            capabilities[key] = int(value, 16)
    if set(capabilities) != {"CapInh", "CapPrm", "CapEff", "CapAmb"} or any(capabilities.values()):
        _fail("privilege_drop_failed")


def _timestamp(value) -> datetime:
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value) is None:
        _fail("invalid_metadata")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)  # noqa: UP017 -- host Python 3.10
    except ValueError:
        _fail("invalid_metadata")


def _metadata(raw: str | None) -> dict:
    """Closed types/enums/hashes only. Assertions never become observed coverage."""
    if raw is None:
        return {"status": "not_supplied", "coverage_verified": False}
    record = _keys(_json(raw), {
        "schema", "instance_id", "captured_at", "source_fingerprint_sha256",
        "migration_ledger_sha256", "coverage", "backups",
    })
    if record["schema"] != "costflow.recovery_metadata.v1" or record["instance_id"] != INSTANCE:
        _fail("invalid_metadata")
    now = datetime.now(timezone.utc)  # noqa: UP017 -- host Python 3.10
    captured = _timestamp(record["captured_at"])
    age = int((now - captured).total_seconds())
    if age < -60:
        _fail("invalid_metadata")
    for field in ("source_fingerprint_sha256", "migration_ledger_sha256"):
        if not isinstance(record[field], str) or HEX64.fullmatch(record[field]) is None:
            _fail("invalid_metadata")
    coverage = _keys(record["coverage"], {
        "all_databases", "global_roles", "attachments", "configuration", "decryption_material",
    })
    if any(not isinstance(value, str) or value not in {"owner_asserted_covered", "excluded", "unknown"}
           for value in coverage.values()):
        _fail("invalid_metadata")
    backups = _keys(record["backups"], {"hourly", "daily_secondary"})
    for kind, value in backups.items():
        if value is None:
            continue
        item = _keys(value, {
            "completed_at", "artifact_sha256", "bytes", "complete", "readback_verified",
            "source_fingerprint_sha256",
        })
        completed = _timestamp(item["completed_at"])
        if completed > captured or type(item["bytes"]) is not int or not 0 < item["bytes"] <= 2**50:
            _fail("invalid_metadata")
        if any(type(item[field]) is not bool for field in ("complete", "readback_verified")):
            _fail("invalid_metadata")
        if (not isinstance(item["artifact_sha256"], str)
                or HEX64.fullmatch(item["artifact_sha256"]) is None
                or item["source_fingerprint_sha256"] != record["source_fingerprint_sha256"]):
            _fail("invalid_metadata")
        backup_age = max(0, int((now - completed).total_seconds()))
        item["age_seconds"] = backup_age
        item["within_recommended_age"] = backup_age <= (7200 if kind == "hourly" else 93600)
    return {
        "status": "owner_asserted_unverified", "coverage_verified": False,
        "capture_age_seconds": max(0, age), "capture_stale": age > 600, **record,
    }


def _run_fixed(key: str, deadline: float) -> str:
    command = COMMANDS.get(key) or TLS_COMMANDS.get(key)
    if command is None:
        _fail("command_not_allowed")
    if os.geteuid() != 0:
        _fail("privileged_read_required")
    expires = min(deadline, time.monotonic() + COMMAND_TIMEOUT)
    if expires <= time.monotonic():
        _fail("time_limit")
    # No inherited HOME/DOCKER_*/PATH/proxy/netrc config; no shell or CLI plugins.
    process = subprocess.Popen(
        command,
        cwd="/",
        env={"LANG": "C", "LC_ALL": "C", **({"TZ": "UTC"} if key in TLS_COMMANDS else {})},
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


def _tls_certificate(text: str) -> dict:
    """Parse only four fixed public fields; discard all unrecognized output."""
    if type(text) is not str or len(text) > 2048 or len(text.splitlines()) != 4:
        _fail("invalid_tls_certificate")
    lines = text.splitlines()
    fields = {}
    for line in lines:
        name = ("notBefore" if line.startswith("notBefore=") else
                "notAfter" if line.startswith("notAfter=") else
                "fingerprint" if re.match(r"sha256 Fingerprint=", line, re.I) else
                "hostname" if line.startswith("Hostname " + TLS_HOSTNAME + " ") else None)
        if name is None or name in fields:
            _fail("invalid_tls_certificate")
        fields[name] = line
    if set(fields) != {"notBefore", "notAfter", "fingerprint", "hostname"}:
        _fail("invalid_tls_certificate")
    dates = []
    for name in ("notBefore", "notAfter"):
        try:
            dates.append(datetime.strptime(fields[name][len(name) + 1:], "%b %d %H:%M:%S %Y GMT")
                         .replace(tzinfo=timezone.utc))  # noqa: UP017 -- host Python 3.10
        except ValueError:
            _fail("invalid_tls_certificate")
    fingerprint = re.fullmatch(r"sha256 Fingerprint=((?:[0-9a-f]{2}:){31}[0-9a-f]{2})",
                               fields["fingerprint"], re.I)
    matches = "Hostname " + TLS_HOSTNAME + " does match certificate"
    mismatch = "Hostname " + TLS_HOSTNAME + " does NOT match certificate"
    if fingerprint is None or dates[0] >= dates[1] or fields["hostname"] not in {matches, mismatch}:
        _fail("invalid_tls_certificate")
    return {
        "not_before": dates[0].strftime("%Y-%m-%dT%H:%M:%SZ"),
        "not_after": dates[1].strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256_fingerprint": fingerprint[1].replace(":", "").lower(),
        "hostname_matches": fields["hostname"] == matches,
    }


def _tls_monitor(text: str, unit: str) -> dict:
    """Closed systemd properties, never status/logs/ExecStart/Environment."""
    if unit not in TLS_MONITOR_UNITS or type(text) is not str or len(text) > 4096:
        _fail("invalid_tls_monitor")
    row = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if not separator or key not in TLS_PROPERTIES or key in row:
            _fail("invalid_tls_monitor")
        row[key] = value
    if row.get("Id") != unit or not {"Id", "LoadState", "ActiveState", "SubState"} <= row.keys():
        _fail("invalid_tls_monitor")
    if ((unit == TLS_MONITOR_TIMER and row.get("Unit") != TLS_MONITOR_SERVICE)
            or ("Unit" in row and row["Unit"] not in {"", TLS_MONITOR_SERVICE})):
        _fail("invalid_tls_monitor")
    choices = {
        "LoadState": {"loaded", "not-found", "error", "masked", "bad-setting", "stub", "merged"},
        "ActiveState": {"active", "reloading", "inactive", "failed", "activating", "deactivating"},
        "SubState": {"dead", "exited", "running", "failed", "auto-restart", "waiting", "elapsed", "start", "stop"},
        "Result": {"", "success", "resources", "timeout", "exit-code", "signal", "core-dump",
                   "watchdog", "start-limit-hit", "protocol"},
        "UnitFileState": {"enabled", "enabled-runtime", "disabled", "static", "indirect", "alias",
                          "linked", "linked-runtime", "masked", "masked-runtime", "generated",
                          "transient", "bad"},
    }
    for field, allowed in choices.items():
        if field in row and row[field] not in allowed:
            _fail("invalid_tls_monitor")
    if "ExecMainStatus" in row:
        if re.fullmatch(r"\d{1,3}", row["ExecMainStatus"]) is None or int(row["ExecMainStatus"]) > 255:
            _fail("invalid_tls_monitor")
        row["ExecMainStatus"] = int(row["ExecMainStatus"])
    for field in ("ExecMainStartTimestamp", "ExecMainExitTimestamp", "LastTriggerUSec"):
        if field not in row:
            continue
        value = row[field]
        if value == "":
            row[field] = None
            continue
        try:
            parsed = datetime.strptime(value, "%a %Y-%m-%d %H:%M:%S UTC")
        except ValueError:
            _fail("invalid_tls_monitor")
        if parsed.strftime("%a %Y-%m-%d %H:%M:%S UTC") != value:
            _fail("invalid_tls_monitor")
        row[field] = parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    return row


def _read_tls_extension(deadline: float) -> dict:
    """Future versioned helper seam, after owner preflight and before UID drop.

    This is not a CLI entry or an activation path. The existing v2 helper and
    consumed TAT authorization remain unchanged. No source caller uses this seam.
    """
    preflight()  # Includes exact entry/instance, approved helper hash and clean env.
    return _tls_raw(deadline)


def _tls_raw(deadline: float) -> dict:
    """Fixed raw collection shared with the independently approved TLS v1 entry."""
    if (type(TLS_MONITOR_UNITS) is not tuple or len(TLS_MONITOR_UNITS) > 2
            or any(type(unit) is not str or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}\.(?:service|timer)", unit
            ) is None for unit in TLS_MONITOR_UNITS)
            or len(set(TLS_MONITOR_UNITS)) != len(TLS_MONITOR_UNITS)):
        _fail("invalid_tls_monitor")
    for path in (TLS_OPENSSL, TLS_CERTIFICATE):
        _trusted(path)
    if TLS_MONITOR_UNITS:
        _trusted(TLS_SYSTEMCTL)
    return {
        "certificate": _run_fixed("tls_certificate", deadline),
        "monitor": [_run_fixed("tls_monitor_" + str(index), deadline)
                    for index, _ in enumerate(TLS_MONITOR_UNITS)],
    }


def _tls_extension(raw: dict) -> dict:
    """Pure closed output adapter, intended after the retained UID/capability drop."""
    _keys(raw, {"certificate", "monitor"})
    if type(raw["monitor"]) is not list or len(raw["monitor"]) != len(TLS_MONITOR_UNITS):
        _fail("invalid_tls_monitor")
    certificate = _tls_certificate(raw["certificate"])
    units = [_tls_monitor(text, unit)
             for text, unit in zip(raw["monitor"], TLS_MONITOR_UNITS, strict=True)]
    return {
        "schema": TLS_SCHEMA, "instance_id": INSTANCE, "hostname": TLS_HOSTNAME,
        "certificate_source": "fixed_public_certificate_file",
        "certificate": certificate,
        "monitor": {"status": "observed" if units else "identity_not_bound", "units": units},
    }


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
    }


def collect() -> dict:
    deadline = time.monotonic() + TOTAL_TIMEOUT
    approval = preflight()
    metadata_raw = _metadata_bytes(approval)
    # This is the entire privileged metadata portion. No children after drop.
    raw = {key: _run_fixed(key, deadline) for key in ("version", "names", "inspect", "stats")}
    _drop_privileges(approval)
    version = _keys(_json(raw["version"]), {"client", "server"})
    if any(
        not isinstance(v, str) or re.fullmatch(r"26\.\d+\.\d+(?:[-+][A-Za-z0-9.]+)?", v) is None
        for v in version.values()
    ):
        _fail("docker_26_required")
    names = _rows(raw["names"])
    if (
        len(names) != 10
        or any(not isinstance(n, str) for n in names)
        or set(names) != set(CONTAINERS)
    ):
        _fail("unexpected_container")
    inspect = _container_rows(
        raw["inspect"], {"name", "image_id", "status", "health"}
    )
    stats = _container_rows(raw["stats"], {"name", "cpu", "memory"})
    containers = []
    for name in CONTAINERS:
        row, sample = inspect[name], stats[name]
        if not isinstance(row["image_id"], str) or IMAGE.fullmatch(row["image_id"]) is None:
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
        if row["health"] not in {"none", "starting", "healthy", "unhealthy"}:
            _fail("invalid_health")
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
                "image_id": row["image_id"],
                "status": row["status"],
                "health": row["health"],
                "cpu_percent": _number(sample["cpu"][:-1], 10000),
                "memory_bytes": {"used": _memory_bytes(parts[0]), "limit": _memory_bytes(parts[1])},
            }
        )
    host = _host()
    metadata = _metadata(metadata_raw)
    if time.monotonic() > deadline:
        _fail("time_limit")
    return {
        "schema": SCHEMA,
        "status": "observed",
        "routine_sha256": approval["script_sha256"],
        "instance_id": INSTANCE,
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),  # noqa: UP017 -- host Python 3.10
        "host": host,
        "containers": containers,
        "recovery_metadata": metadata,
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

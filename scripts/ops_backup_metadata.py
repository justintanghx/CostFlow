"""Temporary, no-argument LOCAL backup metadata probe for Ubuntu Python 3.10.

Preparation only: repository entry refuses execution. An owner-approved copy
must live at /run/costflow-backup-metadata-<its SHA256>/probe.py, root-owned.
No subprocess, network, rclone execution, dump reads, writes or permission changes.
"""

import sys

SCHEMA = "costflow.local_backup_metadata.v1"
INSTANCE = "lhins-aj1j9uqu"
ENTRY_PREFIX = "/run/costflow-backup-metadata-"


def _entry_digest():
    entry = __file__
    if not entry.startswith(ENTRY_PREFIX) or not entry.endswith("/probe.py"):
        return None
    digest = entry[len(ENTRY_PREFIX) : -len("/probe.py")]
    return digest if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) else None


def _startup_error():
    if _entry_digest() is None or sys.argv != [__file__]:
        return "temporary_fixed_entry_required"
    if sys.platform != "linux" or sys.executable != "/usr/bin/python3.10":
        return "ubuntu_python310_required"
    if sys.version_info[:2] != (3, 10):
        return "ubuntu_python310_required"
    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        return "isolated_interpreter_required"
    return None


def _blocked(code):
    sys.stdout.write('{"schema":"' + SCHEMA + '","status":"blocked","error":"' + code + '"}\n')


if __name__ == "__main__":
    _error = _startup_error()
    if _error:
        _blocked(_error)
        raise SystemExit(1)

import os  # noqa: E402

if __name__ == "__main__":
    if os.getuid() != 0 or os.geteuid() != 0:
        _blocked("owner_root_execution_required")
        raise SystemExit(1)
    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):
        _blocked("unsafe_startup_environment")
        raise SystemExit(1)
    os.environ.clear()
    os.chdir("/")

import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import resource  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import PurePosixPath  # noqa: E402

SCRIPT_NAMES = frozenset({"backup.sh", "cf-backup.sh", "onedrive-upload.sh"})
ROOTS = ("/opt/costflow", "/opt/supabase", "/home/ubuntu")
CHILD = re.compile(r"(?:costflow|supabase)(?:-[A-Za-z0-9_-]{1,70})?\Z")
DIRECTORIES = frozenset({"scripts", "admin_service", "config", "supabase"})
CONFIGS = (
    "/home/ubuntu/.config/rclone/rclone.conf",
    "/root/.config/rclone/rclone.conf",
)
BACKUPS = (
    "/opt/costflow/backups/hourly",
    "/opt/costflow/backups/daily",
    "/home/ubuntu/backups",
    "/opt/supabase/backups/hourly",
    "/opt/supabase/backups/daily",
)
CRON_FILES = (
    "/etc/cron.d/costflow-backup",
    "/etc/cron.d/costflow-onedrive",
    "/var/spool/cron/crontabs/root",
    "/var/spool/cron/crontabs/ubuntu",
)
METADATA = "/etc/costflow-host-inventory/recovery-metadata.json"
KEYS = {
    "REMOTE": "route",
    "RCLONE_REMOTE": "route",
    "COSTFLOW_ONEDRIVE_REMOTE": "route",
    "COSTFLOW_RCLONE_REMOTE": "route",
    "CFG": "config",
    "RCLONE_CONFIG_FILE": "config",
    "RCLONE_CONFIG": "config",
    "COSTFLOW_RCLONE_CONFIG": "config",
    "BACKUP_DIR": "backup",
    "COSTFLOW_BACKUP_DIR": "backup",
}
DEFAULT_KEYS = frozenset(
    {
        "COSTFLOW_ONEDRIVE_REMOTE",
        "COSTFLOW_RCLONE_REMOTE",
        "COSTFLOW_RCLONE_CONFIG",
        "RCLONE_CONFIG",
        "COSTFLOW_BACKUP_DIR",
    }
)
HEX = re.compile(r"[0-9a-f]{64}\Z")
UTC_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
ARTIFACT = re.compile(
    r"costflow-\d{8}(?:-[A-Za-z0-9-]{1,70})?\.(?:dump(?:\.(?:zst|gz))?|sql(?:\.(?:zst|gz))?)\Z"
)
MAX_FILE = 131072
MAX_CONFIG = 65536
MAX_TEXT = 1048576
MAX_DIRECTORY = 512
MAX_ENTRIES = 2048
MAX_SCRIPTS = 8
MAX_OUTPUT = 8192


class ProbeError(Exception):
    """Fixed codes only; never serialize exception details or input bytes."""

    def __init__(self, code):
        allowed = {
            "deadline_exceeded",
            "unsafe_ownership_or_mode",
            "ordinary_path_required",
            "single_link_required",
            "fixed_scope_path_required",
            "input_limit_exceeded",
            "input_changed_during_read",
            "metadata_encoding_invalid",
            "metadata_traversal_limit",
            "duplicate_selected_remote",
            "duplicate_remote_type",
            "remote_type_invalid",
            "script_count_limit",
            "cron_count_limit",
            "job_count_limit",
            "completion_metadata_invalid",
            "declared_path_count_limit",
            "untrusted_python_path",
            "untrusted_python_module",
            "temporary_source_hash_mismatch",
            "ubuntu_2204_required",
            "host_namespace_required",
            "output_limit_exceeded",
            "local_metadata_unavailable",
            "temporary_fixed_entry_required",
            "ubuntu_python310_required",
            "isolated_interpreter_required",
            "owner_root_execution_required",
            "unsafe_startup_environment",
        }
        super().__init__(code if code in allowed else "local_metadata_unavailable")


class LocalView:
    """Descriptor-relative, no-symlink reads. Alternate root is test API only."""

    def __init__(self, root="/", owners=(0,), seconds=35):
        self.root = root
        self.owners = frozenset(owners)
        self.deadline = time.monotonic() + seconds
        self.text_bytes = 0
        self.entries = 0

    def budget(self):
        if time.monotonic() > self.deadline:
            raise ProbeError("deadline_exceeded")

    def safe(self, info, directory=False, private=False):
        if info.st_uid not in self.owners or info.st_mode & (0o077 if private else 0o022):
            raise ProbeError("unsafe_ownership_or_mode")
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise ProbeError("ordinary_path_required")
        if not directory and info.st_nlink != 1:
            raise ProbeError("single_link_required")

    def directory(self, path):
        self.budget()
        parsed = PurePosixPath(path)
        if not parsed.is_absolute() or ".." in parsed.parts:
            raise ProbeError("fixed_scope_path_required")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self.root, flags)
        try:
            self.safe(os.fstat(fd), directory=True)
            for part in parsed.parts[1:]:
                self.budget()
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                self.safe(os.fstat(fd), directory=True)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def info(self, path, private=False):
        parent, name = str(PurePosixPath(path).parent), PurePosixPath(path).name
        fd = self.directory(parent)
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            self.safe(info, private=private)
            return info
        finally:
            os.close(fd)

    def read(self, path, limit=MAX_FILE, private=False):
        self.budget()
        parsed = PurePosixPath(path)
        parent = self.directory(str(parsed.parent))
        fd = None
        try:
            fd = os.open(parsed.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            before = os.fstat(fd)
            self.safe(before, private=private)
            if before.st_size > limit:
                raise ProbeError("input_limit_exceeded")
            data = bytearray()
            while True:
                self.budget()
                chunk = os.read(fd, min(4096, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                self.text_bytes += len(chunk)
                if len(data) > limit or self.text_bytes > MAX_TEXT:
                    raise ProbeError("input_limit_exceeded")
            after = os.fstat(fd)
            current = os.stat(parsed.name, dir_fd=parent, follow_symlinks=False)

            def signature(value):
                return (
                    value.st_dev,
                    value.st_ino,
                    value.st_size,
                    value.st_mtime_ns,
                    value.st_ctime_ns,
                )

            if signature(before) != signature(after) or signature(after) != signature(current):
                raise ProbeError("input_changed_during_read")
            try:
                return bytes(data).decode("utf-8", errors="strict")
            except UnicodeError:
                raise ProbeError("metadata_encoding_invalid") from None
        finally:
            if fd is not None:
                os.close(fd)
            os.close(parent)

    def listing(self, path):
        fd = self.directory(path)
        rows = []
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    self.budget()
                    self.entries += 1
                    if len(rows) >= MAX_DIRECTORY or self.entries > MAX_ENTRIES:
                        raise ProbeError("metadata_traversal_limit")
                    rows.append((entry.name, entry.stat(follow_symlinks=False)))
            return sorted(rows, key=lambda row: row[0])
        finally:
            os.close(fd)


def _configuration_path(value):
    if value in CONFIGS:
        return True
    path = PurePosixPath(value)
    if (
        path.name != "rclone.conf"
        or ".." in path.parts
        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None
    ):
        return False
    for root in ROOTS[:2]:
        if path.is_relative_to(root):
            parents = path.relative_to(root).parts[:-1]
            return len(parents) <= 2 and all(
                part in {"config", "rclone", ".config", "supabase"} for part in parents
            )
    return False


def _backup_path(value):
    path = PurePosixPath(value)
    if (
        path.name != "backups"
        or ".." in path.parts
        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None
    ):
        return False
    for root in ROOTS:
        if path.is_relative_to(root):
            parents = path.relative_to(root).parts[:-1]
            if root == "/home/ubuntu" and parents and CHILD.fullmatch(parents[0]) is None:
                return False
            return len(parents) <= 2 and all(
                part in DIRECTORIES or CHILD.fullmatch(part) for part in parents
            )
    return False


def declarations(text):
    result = {"routes": [], "config_paths": [], "backup_roots": [], "unresolved": False}
    seen = set()
    for line in text.splitlines():
        key_match = re.match(r"\s*(?:export\s+)?([A-Z_]+)=", line)
        if key_match and key_match[1] in KEYS and len(line) > 300:
            result["unresolved"] = True
            continue
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Z_]+)=(.{0,256})\s*", line)
        if key_match and key_match[1] in KEYS and match is None:
            result["unresolved"] = True
        if not match or match[1] not in KEYS:
            continue
        key, value = match[1], match[2].strip()
        if key in seen:
            result["unresolved"] = True
            continue
        seen.add(key)
        if value[:1] in {"'", '"'} and value[-1:] == value[:1]:
            value = value[1:-1]
        default = re.fullmatch(r"\$\{([A-Z_]+):-([^{}]*)\}", value)
        origin = "literal_declaration"
        if default:
            if default[1] not in DEFAULT_KEYS:
                result["unresolved"] = True
                continue
            value, origin = default[2], "default_not_effective_environment"
        kind = KEYS[key]
        if kind == "route":
            route = re.fullmatch(
                r"([A-Za-z][A-Za-z0-9_-]{0,31}):(CostFlowBackups|costflow-backups)(?:/(hourly|daily))?",
                value,
            )
            if route:
                item = {
                    "alias": route[1],
                    "prefix": route[2] + ("/" + route[3] if route[3] else ""),
                    "origin": origin,
                }
                if item not in result["routes"]:
                    result["routes"].append(item)
            else:
                result["unresolved"] = True
        elif kind == "config" and _configuration_path(value):
            if value not in result["config_paths"]:
                result["config_paths"].append(value)
        elif kind == "backup" and _backup_path(value):
            if value not in result["backup_roots"]:
                result["backup_roots"].append(value)
        else:
            result["unresolved"] = True
    return result


def remote_types(text, aliases):
    """Only section alias + backend type. Discard every other key/value line."""
    selected = {}
    section = None
    seen_sections = set()
    for line in text.splitlines():
        header = re.fullmatch(r"\s*\[([^\]\r\n]{1,64})\]\s*", line)
        if header:
            section = header[1] if header[1] in aliases else None
            if section is not None:
                if section in seen_sections:
                    raise ProbeError("duplicate_selected_remote")
                seen_sections.add(section)
                selected[section] = "unknown"
            continue
        if section is None:
            continue
        value = re.fullmatch(r"\s*type\s*=\s*([a-z]{1,20})\s*", line)
        if value:
            if selected[section] != "unknown":
                raise ProbeError("duplicate_remote_type")
            selected[section] = (
                value[1] if value[1] in {"onedrive", "crypt", "alias", "local"} else "unsupported"
            )
        elif re.match(r"\s*type\s*=", line):
            raise ProbeError("remote_type_invalid")
    return [{"alias": name, "type": selected[name]} for name in sorted(selected)]


def _scripts(view):
    found = []
    for root in ROOTS:
        pending = [(root, 0)]
        while pending:
            directory, depth = pending.pop(0)
            try:
                rows = view.listing(directory)
            except FileNotFoundError:
                continue
            for name, info in rows:
                path = str(PurePosixPath(directory) / name)
                if name in SCRIPT_NAMES:
                    view.safe(info)
                    found.append(path)
                    if len(found) > MAX_SCRIPTS:
                        raise ProbeError("script_count_limit")
                elif (
                    stat.S_ISDIR(info.st_mode)
                    and depth < 2
                    and (
                        (directory == "/home/ubuntu" and CHILD.fullmatch(name))
                        or (
                            directory != "/home/ubuntu"
                            and (name in DIRECTORIES or CHILD.fullmatch(name))
                        )
                    )
                ):
                    pending.append((path, depth + 1))
    return sorted(set(found))


def _cron(view, scripts):
    rows = []
    paths = set(CRON_FILES)
    try:
        for name, info in view.listing("/etc/cron.d"):
            if re.fullmatch(r"(?:costflow|supabase)[A-Za-z0-9_-]{0,60}", name):
                view.safe(info)
                paths.add("/etc/cron.d/" + name)
    except FileNotFoundError:
        pass
    if len(paths) > 12:
        raise ProbeError("cron_count_limit")
    for path in sorted(paths):
        try:
            text = view.read(path, 32768)
        except FileNotFoundError:
            continue
        settings = declarations(text)
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            for script in scripts:
                if re.search(r"(?:^|[\s\"'])" + re.escape(script) + r"(?:$|[\s\"'])", line):
                    inline = []
                    for assignment in re.finditer(
                        r"""(?:^|\s)([A-Z_]+)=("[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)""", line
                    ):
                        if assignment[1] in KEYS:
                            inline.append(assignment[1] + "=" + assignment[2])
                    job_settings = declarations("\n".join(inline))
                    declared = {
                        key: settings[key] + job_settings[key]
                        for key in ("routes", "config_paths", "backup_roots")
                    }
                    declared["unresolved"] = settings["unresolved"] or job_settings["unresolved"]
                    fields = line.split()
                    if len(fields) < 6 or any(
                        re.fullmatch(r"[0-9*/,\-]{1,24}", field) is None for field in fields[:5]
                    ):
                        rows.append(
                            {
                                "file": path,
                                "script": script,
                                "schedule": "unknown",
                                "user": "unknown",
                                "declarations": declared,
                            }
                        )
                        continue
                    user = (
                        fields[5] if path.startswith("/etc/cron.d/") else PurePosixPath(path).name
                    )
                    rows.append(
                        {
                            "file": path,
                            "script": script,
                            "schedule": " ".join(fields[:5]),
                            "user": user if user in {"root", "ubuntu"} else "unknown",
                            "declarations": declared,
                        }
                    )
                    if len(rows) > 12:
                        raise ProbeError("job_count_limit")
        if len(rows) > 12:
            raise ProbeError("job_count_limit")
    return rows


def _timestamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 -- Ubuntu Python 3.10


def _backups(view, paths):
    result = []
    for path in sorted(paths):
        try:
            rows = view.listing(path)
        except FileNotFoundError:
            continue
        artifacts = []
        for name, info in rows:
            if ARTIFACT.fullmatch(name):
                view.safe(info)
                artifacts.append((name, info))
        latest = sorted(artifacts, key=lambda row: (row[1].st_mtime_ns, row[0]), reverse=True)[:2]
        records = []
        for name, info in latest:
            assertion = None
            receipt_status = "absent"
            try:
                raw = view.read(path + "/" + name + ".sha256", 512)
                match = re.fullmatch(
                    r"([0-9a-f]{64})(?:[ \t]+\*?" + re.escape(name) + r")?\n?", raw
                )
                if match:
                    assertion = match[1]
                    receipt_status = "syntax_valid_assertion"
                else:
                    receipt_status = "invalid"
            except FileNotFoundError:
                pass
            records.append(
                {
                    "key": name,
                    "bytes": info.st_size,
                    "mtime_utc": _timestamp(info.st_mtime),
                    "recorded_sha256_assertion": assertion,
                    "checksum_receipt_status": receipt_status,
                    "dump_content_read": False,
                    "hash_verified": False,
                    "completed_at": None,
                    "completion_verified": False,
                }
            )
        result.append(
            {
                "directory": path,
                "entries_scanned": len(rows),
                "artifact_count": len(artifacts),
                "artifact_bytes": sum(info.st_size for _, info in artifacts),
                "scan_complete": True,
                "latest": records,
            }
        )
    return result


def _completion(view):
    try:
        text = view.read(METADATA, 8192, private=True)
    except FileNotFoundError:
        return None

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ProbeError("completion_metadata_invalid")
            value[key] = item
        return value

    try:
        record = json.loads(text, object_pairs_hook=unique)
        if set(record) != {
            "schema",
            "instance_id",
            "captured_at",
            "source_fingerprint_sha256",
            "migration_ledger_sha256",
            "coverage",
            "backups",
        }:
            raise ValueError
        if record["schema"] != "costflow.recovery_metadata.v1" or record["instance_id"] != INSTANCE:
            raise ValueError
        for key in ("source_fingerprint_sha256", "migration_ledger_sha256"):
            if not isinstance(record[key], str) or HEX.fullmatch(record[key]) is None:
                raise ValueError
        if (
            not isinstance(record["captured_at"], str)
            or UTC_TIME.fullmatch(record["captured_at"]) is None
        ):
            raise ValueError
        captured = datetime.strptime(record["captured_at"], "%Y-%m-%dT%H:%M:%SZ")
        coverage = record["coverage"]
        if set(coverage) != {
            "all_databases",
            "global_roles",
            "attachments",
            "configuration",
            "decryption_material",
        } or any(
            value not in {"unknown", "excluded", "owner_asserted_covered"}
            for value in coverage.values()
        ):
            raise ValueError
        if set(record["backups"]) != {"hourly", "daily_secondary"}:
            raise ValueError
        for item in record["backups"].values():
            if item is None:
                continue
            if set(item) != {
                "completed_at",
                "artifact_sha256",
                "bytes",
                "complete",
                "readback_verified",
                "source_fingerprint_sha256",
            }:
                raise ValueError
            if type(item["bytes"]) is not int or not 0 < item["bytes"] <= 2**50:
                raise ValueError
            if any(type(item[field]) is not bool for field in ("complete", "readback_verified")):
                raise ValueError
            if (
                not isinstance(item["artifact_sha256"], str)
                or HEX.fullmatch(item["artifact_sha256"]) is None
                or item["source_fingerprint_sha256"] != record["source_fingerprint_sha256"]
            ):
                raise ValueError
            if (
                not isinstance(item["completed_at"], str)
                or UTC_TIME.fullmatch(item["completed_at"]) is None
            ):
                raise ValueError
            if datetime.strptime(item["completed_at"], "%Y-%m-%dT%H:%M:%SZ") > captured:
                raise ValueError
        return {
            "file": METADATA,
            "record_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "captured_at": record["captured_at"],
            "backups": record["backups"],
            "assertion_only": True,
            "local_artifact_binding_verified": False,
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ProbeError("completion_metadata_invalid") from None


def collect(view):
    scripts = []
    config_paths = set(CONFIGS)
    backup_paths = set(BACKUPS)
    for path in _scripts(view):
        source = view.read(path)
        settings = declarations(source)
        scripts.append(
            {
                "path": path,
                "sha256": hashlib.sha256(source.encode()).hexdigest(),
                "declarations": settings,
            }
        )
        config_paths.update(settings["config_paths"])
        for backup in settings["backup_roots"]:
            if backup == "/home/ubuntu/backups":
                backup_paths.add(backup)
            else:
                backup_paths.update({backup + "/hourly", backup + "/daily"})
    cron = _cron(view, [item["path"] for item in scripts])
    for item in cron:
        config_paths.update(item["declarations"]["config_paths"])
    if len(config_paths) > 6 or len(backup_paths) > 8:
        raise ProbeError("declared_path_count_limit")
    aliases = {route["alias"] for item in scripts for route in item["declarations"]["routes"]}
    aliases.update(route["alias"] for item in cron for route in item["declarations"]["routes"])
    configs = []
    for path in sorted(config_paths):
        try:
            info = view.info(path, private=True)
            content = view.read(path, MAX_CONFIG, private=True)
            encrypted = content.startswith("RCLONE_ENCRYPT_V0:")
            types = [] if encrypted else remote_types(content, aliases)
        except FileNotFoundError:
            continue
        configs.append(
            {
                "path": path,
                "owner_uid": info.st_uid,
                "mode": format(stat.S_IMODE(info.st_mode), "04o"),
                "selected_remote_types": types,
                "encrypted_configuration": encrypted,
                "credential_values_returned": False,
            }
        )
    return {
        "schema": SCHEMA,
        "instance_id": INSTANCE,
        "probe_sha256": getattr(view, "source_sha256", None),
        "status": "metadata_only",
        "observed_at": _timestamp(time.time()),
        "scripts": scripts,
        "matching_cron": cron,
        "configs": configs,
        "backups": _backups(view, backup_paths),
        "prior_owner_completion_metadata": _completion(view),
        "scope": {
            "local_only": True,
            "instance_identity_observed": False,
            "runtime_preflight_verified": getattr(view, "source_sha256", None) is not None,
            "subprocesses_started": 0,
            "dump_contents_read": False,
            "credential_values_returned": False,
            "process_environment_values_read": False,
            "nonsecret_route_declarations_only": True,
            "remote_access_performed": False,
            "writes_performed": False,
            "effective_runtime_route_verified": False,
            "production_restore_accepted": False,
            "transfer_performed": False,
        },
        "budget": {"entries_scanned": view.entries, "text_bytes_read": view.text_bytes},
    }


def _resource_limits():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))


def _preflight():
    error = _startup_error()
    if error:
        raise ProbeError(error)
    if os.getuid() != 0 or os.geteuid() != 0:
        raise ProbeError("owner_root_execution_required")
    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):
        raise ProbeError("unsafe_startup_environment")
    os.environ.clear()
    os.chdir("/")
    entry = LocalView()
    # Runtime and imports use the same isolated Ubuntu contract as host inventory.
    if not set(sys.path) <= {
        "/usr/lib/python310.zip",
        "/usr/lib/python3.10",
        "/usr/lib/python3.10/lib-dynload",
    }:
        raise ProbeError("untrusted_python_path")
    for module in tuple(sys.modules.values()):
        origin = getattr(module, "__file__", None)
        if origin and module is not sys.modules.get("__main__"):
            if not PurePosixPath(origin).is_relative_to("/usr/lib/python3.10"):
                raise ProbeError("untrusted_python_module")
            entry.info(origin)
    source = entry.read(__file__)
    if hashlib.sha256(source.encode()).hexdigest() != _entry_digest():
        raise ProbeError("temporary_source_hash_mismatch")
    entry.info("/usr/bin/python3.10")
    release = entry.read("/usr/lib/os-release", 4096)
    if not re.search(r"^ID=ubuntu$", release, re.M) or not re.search(
        r'^VERSION_ID="22\.04"$', release, re.M
    ):
        raise ProbeError("ubuntu_2204_required")
    with open("/proc/1/comm", encoding="ascii") as handle:
        if handle.read(256).strip() != "systemd":
            raise ProbeError("host_namespace_required")
    if os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino:
        raise ProbeError("host_namespace_required")
    _resource_limits()
    owners = {0}
    try:
        parent = entry.directory("/home")
        try:
            home = os.stat("ubuntu", dir_fd=parent, follow_symlinks=False)
            if (
                not stat.S_ISDIR(home.st_mode)
                or home.st_mode & 0o022
                or not 0 <= home.st_uid < 65534
            ):
                raise ProbeError("unsafe_ownership_or_mode")
            owners.add(home.st_uid)
        finally:
            os.close(parent)
    except FileNotFoundError:
        pass
    view = LocalView(owners=owners)
    view.source_sha256 = _entry_digest()
    return view


def main():
    def deadline(_signum, _frame):
        raise ProbeError("deadline_exceeded")

    try:
        signal.signal(signal.SIGALRM, deadline)
        signal.setitimer(signal.ITIMER_REAL, 37)
        record = collect(_preflight())
        rendered = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n"
        if len(rendered.encode()) > MAX_OUTPUT:
            raise ProbeError("output_limit_exceeded")
        signal.setitimer(signal.ITIMER_REAL, 0)
        sys.stdout.write(rendered)
        return 0
    except ProbeError as error:
        signal.setitimer(signal.ITIMER_REAL, 0)
        _blocked(str(error))
        return 1
    except Exception:
        signal.setitimer(signal.ITIMER_REAL, 0)
        _blocked("local_metadata_unavailable")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

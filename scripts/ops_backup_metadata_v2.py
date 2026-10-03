"""Temporary, no-argument LOCAL backup metadata probe for Ubuntu Python 3.10.

Preparation only: repository entry refuses execution. An owner-approved copy
must live at /run/costflow-backup-metadata-<its SHA256>/probe.py, root-owned.
No subprocess, network, rclone execution, dump reads, writes or permission changes.
"""

import sys

SCHEMA = "costflow.local_backup_metadata.v2"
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


def _blocked(code, diagnostic=None):
    if diagnostic is None:
        sys.stdout.write(
            '{"schema":"'
            + SCHEMA
            + '","status":"blocked","error":"'
            + code
            + '","diagnostic":{"stage":"startup","path_category":"fixed_entry"}}\n'
        )
    else:
        sys.stdout.write(
            json.dumps(
                {"schema": SCHEMA, "status": "blocked", "error": code, "diagnostic": diagnostic},
                separators=(",", ":"),
            )
            + "\n"
        )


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
ROOTS = ("/opt/costflow", "/home/ubuntu")
KNOWN_SCRIPTS = (
    "/opt/costflow/backup.sh",
    "/opt/costflow/onedrive-upload.sh",
    "/home/ubuntu/cf-backup.sh",
)
HOME_UID = 1000
CRON_SPOOL = "/var/spool/cron/crontabs"
CRON_GID = 112
CRON_ROOT_UID = 0
CHILD = re.compile(r"(?:costflow|supabase)(?:-[A-Za-z0-9_-]{1,70})?\Z")
DIRECTORIES = frozenset({"scripts", "admin_service", "config", "supabase"})
CONFIGS = ("/home/ubuntu/.config/rclone/rclone.conf",)
BACKUPS = (
    "/opt/costflow/backups/hourly",
    "/opt/costflow/backups/daily",
    "/home/ubuntu/backups",
)
CRON_FILES = ()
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


STAGES = frozenset(
    {
        "startup",
        "runtime",
        "home_identity",
        "script_discovery",
        "script_read",
        "system_cron",
        "cron_spool_stat_only",
        "rclone_config",
        "backup_metadata",
        "owner_completion",
        "output",
        "delivery_runtime",
        "delivery_binary",
        "delivery_staging",
        "unspecified",
    }
)
CATEGORIES = frozenset(
    {
        "fixed_entry",
        "runtime_stdlib",
        "runtime_interpreter",
        "runtime_binary",
        "runtime_source",
        "runtime_os_release",
        "fixed_ancestor",
        "ubuntu_home",
        "known_script",
        "script_ancestor",
        "system_cron_directory",
        "system_cron_file",
        "cron_spool_parent",
        "cron_spool_root",
        "cron_spool_ubuntu",
        "rclone_config",
        "rclone_ancestor",
        "backup_directory",
        "backup_artifact",
        "checksum_sidecar",
        "owner_completion_record",
        "owner_completion_ancestor",
        "scope_path",
        "not_reported",
    }
)
REASONS = frozenset(
    {
        "owner_not_allowed",
        "group_or_other_writable",
        "private_group_or_other_access",
        "ordinary_directory_required",
        "ordinary_file_required",
        "single_link_required",
        "home_uid_drift",
        "home_directory_invalid",
        "cron_parent_identity_drift",
        "cron_leaf_identity_drift",
        "unavailable",
        "not_reported",
    }
)


def path_category(path, stage):
    if path == CRON_SPOOL:
        return "cron_spool_parent"
    if path in {CRON_SPOOL + "/root", CRON_SPOOL + "/ubuntu"}:
        return "cron_spool_" + PurePosixPath(path).name
    if path == "/home/ubuntu":
        return "ubuntu_home"
    if path in KNOWN_SCRIPTS:
        return "known_script"
    if path in CONFIGS:
        return "rclone_config"
    if path == METADATA:
        return "owner_completion_record"
    if path == "/usr/bin/python3.10":
        return "runtime_interpreter"
    if path in {"/usr/bin/env", "/usr/bin/timeout"}:
        return "runtime_binary"
    if path == "/usr/lib/os-release":
        return "runtime_os_release"
    if path.startswith(ENTRY_PREFIX):
        return "runtime_source"
    if path.startswith("/usr/lib/python3.10/"):
        return "runtime_stdlib"
    if path == "/etc/cron.d":
        return "system_cron_directory"
    if path.startswith("/etc/cron.d/"):
        return "system_cron_file"
    if path in BACKUPS or path in {"/opt/costflow/backups", "/home/ubuntu/backups"}:
        return "backup_directory"
    if ARTIFACT.fullmatch(PurePosixPath(path).name):
        return "backup_artifact"
    if path.endswith(".sha256"):
        return "checksum_sidecar"
    return {
        "script_discovery": "script_ancestor",
        "script_read": "script_ancestor",
        "rclone_config": "rclone_ancestor",
        "owner_completion": "owner_completion_ancestor",
    }.get(stage, "fixed_ancestor")


class ProbeError(Exception):
    """Fixed codes only; never serialize exception details or input bytes."""

    def __init__(
        self,
        code,
        *,
        stage="unspecified",
        category="not_reported",
        reason="not_reported",
        info=None,
        owners=(),
    ):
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
        stage = stage if stage in STAGES else "unspecified"
        category = category if category in CATEGORIES else "not_reported"
        reason = reason if reason in REASONS else "not_reported"
        self.diagnostic = {
            "stage": stage,
            "path_category": category,
            "reason": reason,
            "issue_id": stage + "." + category + "." + reason,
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
                else "symlink"
                if stat.S_ISLNK(info.st_mode)
                else "other",
            }
            self.diagnostic["allowed_uids"] = sorted(owners)[:2]
        if category == "cron_spool_parent":
            self.diagnostic["expected"] = {
                "uid": CRON_ROOT_UID,
                "gid": CRON_GID,
                "mode": "1730",
                "type": "directory",
            }
        elif category in {"cron_spool_root", "cron_spool_ubuntu"}:
            self.diagnostic["expected"] = {
                "uid": CRON_ROOT_UID if category.endswith("root") else HOME_UID,
                "gid": CRON_GID,
                "mode": "0600",
                "type": "file",
                "links": 1,
            }


class LocalView:
    """Descriptor-relative, no-symlink reads. Alternate root is test API only."""

    def __init__(self, root="/", owners=(0,), seconds=35):
        self.root = root
        self.owners = frozenset(owners)
        self.deadline = time.monotonic() + seconds
        self.text_bytes = 0
        self.entries = 0
        self.stage = "runtime"

    def error(self, code, path="", reason="not_reported", info=None):
        return ProbeError(
            code,
            stage=self.stage,
            category=path_category(path, self.stage),
            reason=reason,
            info=info,
            owners=self.owners,
        )

    def budget(self):
        if time.monotonic() > self.deadline:
            raise ProbeError("deadline_exceeded")

    def safe(self, info, directory=False, private=False, path=""):
        if info.st_uid not in self.owners:
            raise self.error("unsafe_ownership_or_mode", path, "owner_not_allowed", info)
        if info.st_mode & (0o077 if private else 0o022):
            raise self.error(
                "unsafe_ownership_or_mode",
                path,
                "private_group_or_other_access" if private else "group_or_other_writable",
                info,
            )
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise self.error(
                "ordinary_path_required",
                path,
                "ordinary_directory_required" if directory else "ordinary_file_required",
                info,
            )
        if not directory and info.st_nlink != 1:
            raise self.error("single_link_required", path, "single_link_required", info)

    def directory(self, path):
        self.budget()
        parsed = PurePosixPath(path)
        if not parsed.is_absolute() or ".." in parsed.parts:
            raise ProbeError("fixed_scope_path_required")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = None
        current_path = PurePosixPath("/")
        try:
            fd = os.open(self.root, flags)
            self.safe(os.fstat(fd), directory=True, path="/")
            for part in parsed.parts[1:]:
                self.budget()
                current_path /= part
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                self.safe(os.fstat(fd), directory=True, path=str(current_path))
            return fd
        except FileNotFoundError:
            if fd is not None:
                os.close(fd)
            raise
        except OSError:
            if fd is not None:
                os.close(fd)
            raise self.error(
                "local_metadata_unavailable", str(current_path), "unavailable"
            ) from None
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise

    def info(self, path, private=False):
        parent, name = str(PurePosixPath(path).parent), PurePosixPath(path).name
        fd = self.directory(parent)
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            self.safe(info, private=private, path=path)
            return info
        except FileNotFoundError:
            raise
        except OSError:
            raise self.error("local_metadata_unavailable", path, "unavailable") from None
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
            self.safe(before, private=private, path=path)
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
        except FileNotFoundError:
            raise
        except OSError:
            raise self.error("local_metadata_unavailable", path, "unavailable") from None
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
        except FileNotFoundError:
            raise
        except OSError:
            raise self.error("local_metadata_unavailable", path, "unavailable") from None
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
    # These exact ordinary files were observed by the owner at 12:33:17 UTC.
    # Do not discover guessed deployment trees or enumerate the ubuntu home.
    found = []
    view.stage = "script_discovery"
    for path in KNOWN_SCRIPTS:
        try:
            view.info(path)
        except FileNotFoundError:
            continue
        found.append(path)
    return found


def _cron_spool_metadata(view):
    """Validate only the observed spool shape; never open cron leaf contents.

    No writable-parent exception is added to LocalView. Only this fixed
    metadata-only branch may inspect root:112/1730 and its two known leaves.
    A drift is visible but cannot suppress useful static backup metadata.
    """
    result = {
        "policy": "fixed_stat_only_no_cron_spool_content",
        "status": "unqualified",
        "content_read": False,
        "job_routing_verified": False,
        "files": [],
    }
    root_view = LocalView(
        root=view.root, owners=(CRON_ROOT_UID,), seconds=max(0, view.deadline - time.monotonic())
    )
    root_view.stage = "cron_spool_stat_only"
    parent_fd = spool_fd = None
    before = None

    def signature(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_uid,
            info.st_gid,
            info.st_mode,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    try:
        parent_fd = root_view.directory("/var/spool/cron")
        root_view.budget()
        spool_fd = os.open(
            "crontabs",
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent_fd,
        )
        before = os.fstat(spool_fd)
        if (
            not stat.S_ISDIR(before.st_mode)
            or before.st_uid != CRON_ROOT_UID
            or before.st_gid != CRON_GID
            or stat.S_IMODE(before.st_mode) != 0o1730
        ):
            raise ProbeError(
                "unsafe_ownership_or_mode",
                stage="cron_spool_stat_only",
                category="cron_spool_parent",
                reason="cron_parent_identity_drift",
                info=before,
                owners=(CRON_ROOT_UID,),
            )
        result["parent"] = {
            "uid": before.st_uid,
            "gid": before.st_gid,
            "mode": format(stat.S_IMODE(before.st_mode), "04o"),
        }
        for name, uid in (("root", CRON_ROOT_UID), ("ubuntu", HOME_UID)):
            root_view.budget()
            try:
                info = os.stat(name, dir_fd=spool_fd, follow_symlinks=False)
            except FileNotFoundError:
                result["files"].append({"user": name, "status": "absent", "content_read": False})
                continue
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != uid
                or info.st_gid != CRON_GID
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ProbeError(
                    "unsafe_ownership_or_mode",
                    stage="cron_spool_stat_only",
                    category="cron_spool_" + name,
                    reason="cron_leaf_identity_drift",
                    info=info,
                    owners=(uid,),
                )
            result["files"].append(
                {
                    "user": name,
                    "status": "metadata_only",
                    "uid": info.st_uid,
                    "gid": info.st_gid,
                    "mode": "0600",
                    "content_read": False,
                }
            )
        current = os.stat("crontabs", dir_fd=parent_fd, follow_symlinks=False)
        if signature(before) != signature(os.fstat(spool_fd)) or signature(before) != signature(
            current
        ):
            raise root_view.error("input_changed_during_read", CRON_SPOOL)
        result["status"] = "metadata_only"
    except FileNotFoundError:
        result["status"] = "absent"
    except ProbeError as error:
        if str(error) == "deadline_exceeded":
            raise
        result.update(error=str(error), diagnostic=error.diagnostic)
    except OSError:
        result.update(
            error="local_metadata_unavailable",
            diagnostic={
                "stage": "cron_spool_stat_only",
                "path_category": "cron_spool_parent",
                "reason": "unavailable",
                "issue_id": "cron_spool_stat_only.cron_spool_parent.unavailable",
            },
        )
    finally:
        for fd in (spool_fd, parent_fd):
            if fd is not None:
                os.close(fd)
    return result


def _timestamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 -- Ubuntu Python 3.10


def _backups(view, paths):
    view.stage = "backup_metadata"
    result = []
    for path in sorted(paths):
        try:
            rows = view.listing(path)
        except FileNotFoundError:
            continue
        artifacts = []
        for name, info in rows:
            if ARTIFACT.fullmatch(name):
                view.safe(info, path=path + "/" + name)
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


def collect(view):
    scripts = []
    config_paths = set(CONFIGS)
    backup_paths = set(BACKUPS)
    for path in _scripts(view):
        view.stage = "script_read"
        source = view.read(path)
        settings = declarations(source)
        scripts.append(
            {
                "path": path,
                "sha256": hashlib.sha256(source.encode()).hexdigest(),
                "declarations": settings,
            }
        )
        # Declarations are reported as static assertions. Do not read guessed
        # overrides that were not among the owner's observed paths.
    cron = []  # System-cron content was not among the observed file paths.
    spool = _cron_spool_metadata(view)
    if len(config_paths) > 6 or len(backup_paths) > 8:
        raise ProbeError("declared_path_count_limit")
    aliases = {route["alias"] for item in scripts for route in item["declarations"]["routes"]}
    aliases.update(route["alias"] for item in cron for route in item["declarations"]["routes"])
    configs = []
    for path in sorted(config_paths):
        view.stage = "rclone_config"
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
        "matching_system_cron": cron,
        "cron_spool_metadata": spool,
        "metadata_completeness": "core_static_metadata_only_cron_spool_content_unread",
        "configs": configs,
        "backups": _backups(view, backup_paths),
        "prior_owner_completion_metadata": None,
        "scope": {
            "local_only": True,
            "instance_identity_observed": False,
            "runtime_preflight_verified": getattr(view, "source_sha256", None) is not None,
            "subprocesses_started": 0,
            "dump_contents_read": False,
            "credential_values_returned": False,
            "process_environment_values_read": False,
            "nonsecret_route_declarations_only": True,
            "fixed_observed_paths_only": True,
            "declared_extra_paths_read": False,
            "cron_spool_contents_read": False,
            "system_cron_contents_read": False,
            "owner_completion_contents_read": False,
            "cron_job_routing_complete": False,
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
    entry.stage = "home_identity"
    owners = {0}
    try:
        parent = entry.directory("/home")
        try:
            home = os.stat("ubuntu", dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(home.st_mode) or home.st_mode & 0o022 or home.st_uid != HOME_UID:
                raise ProbeError(
                    "unsafe_ownership_or_mode",
                    stage="home_identity",
                    category="ubuntu_home",
                    reason="home_uid_drift"
                    if home.st_uid != HOME_UID
                    else "home_directory_invalid",
                    info=home,
                    owners=(HOME_UID,),
                )
            owners.add(home.st_uid)
        finally:
            os.close(parent)
    except FileNotFoundError:
        raise ProbeError(
            "local_metadata_unavailable",
            stage="home_identity",
            category="ubuntu_home",
            reason="unavailable",
        ) from None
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
        _blocked(str(error), error.diagnostic)
        return 1
    except Exception:
        signal.setitimer(signal.ITIMER_REAL, 0)
        _blocked("local_metadata_unavailable", ProbeError("local_metadata_unavailable").diagnostic)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

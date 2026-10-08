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
PROBE_SOURCE = b'"""Temporary, no-argument LOCAL backup metadata probe for Ubuntu Python 3.10.\n\nPreparation only: repository entry refuses execution. An owner-approved copy\nmust live at /run/costflow-backup-metadata-<its SHA256>/probe.py, root-owned.\nNo subprocess, network, rclone execution, dump reads, writes or permission changes.\n"""\n\nimport sys\n\nSCHEMA = "costflow.local_backup_metadata.v3"\nINSTANCE = "lhins-aj1j9uqu"\nENTRY_PREFIX = "/run/costflow-backup-metadata-"\n\n\ndef _entry_digest():\n    entry = __file__\n    if not entry.startswith(ENTRY_PREFIX) or not entry.endswith("/probe.py"):\n        return None\n    digest = entry[len(ENTRY_PREFIX) : -len("/probe.py")]\n    return digest if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) else None\n\n\ndef _startup_error():\n    if _entry_digest() is None or sys.argv != [__file__]:\n        return "temporary_fixed_entry_required"\n    if sys.platform != "linux" or sys.executable != "/usr/bin/python3.10":\n        return "ubuntu_python310_required"\n    if sys.version_info[:2] != (3, 10):\n        return "ubuntu_python310_required"\n    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):\n        return "isolated_interpreter_required"\n    return None\n\n\ndef _blocked(code, diagnostic=None):\n    if diagnostic is None:\n        sys.stdout.write(\n            \'{"schema":"\'\n            + SCHEMA\n            + \'","status":"blocked","error":"\'\n            + code\n            + \'","diagnostic":{"stage":"startup","path_category":"fixed_entry"}}\\n\'\n        )\n    else:\n        sys.stdout.write(\n            json.dumps(\n                {"schema": SCHEMA, "status": "blocked", "error": code, "diagnostic": diagnostic},\n                separators=(",", ":"),\n            )\n            + "\\n"\n        )\n\n\nif __name__ == "__main__":\n    _error = _startup_error()\n    if _error:\n        _blocked(_error)\n        raise SystemExit(1)\n\nimport os  # noqa: E402\n\nif __name__ == "__main__":\n    if os.getuid() != 0 or os.geteuid() != 0:\n        _blocked("owner_root_execution_required")\n        raise SystemExit(1)\n    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):\n        _blocked("unsafe_startup_environment")\n        raise SystemExit(1)\n    os.environ.clear()\n    os.chdir("/")\n\nimport hashlib  # noqa: E402\nimport json  # noqa: E402\nimport re  # noqa: E402\nimport resource  # noqa: E402\nimport signal  # noqa: E402\nimport stat  # noqa: E402\nimport time  # noqa: E402\nfrom datetime import datetime, timezone  # noqa: E402\nfrom pathlib import PurePosixPath  # noqa: E402\n\nROOTS = ("/opt/costflow", "/home/ubuntu")\nKNOWN_SCRIPTS = (\n    "/opt/costflow/backup.sh",\n    "/opt/costflow/onedrive-upload.sh",\n    "/home/ubuntu/cf-backup.sh",\n)\nHOME_UID = 1000\nCRON_SPOOL = "/var/spool/cron/crontabs"\nCRON_GID = 112\nCRON_ROOT_UID = 0\nCHILD = re.compile(r"(?:costflow|supabase)(?:-[A-Za-z0-9_-]{1,70})?\\Z")\nDIRECTORIES = frozenset({"scripts", "admin_service", "config", "supabase"})\nCONFIGS = ("/home/ubuntu/.config/rclone/rclone.conf",)\nBACKUPS = (\n    "/opt/costflow/backups/hourly",\n    "/opt/costflow/backups/daily",\n    "/home/ubuntu/backups",\n)\nMETADATA = "/etc/costflow-host-inventory/recovery-metadata.json"\nKEYS = {\n    "REMOTE": "route",\n    "RCLONE_REMOTE": "route",\n    "COSTFLOW_ONEDRIVE_REMOTE": "route",\n    "COSTFLOW_RCLONE_REMOTE": "route",\n    "CFG": "config",\n    "RCLONE_CONFIG_FILE": "config",\n    "RCLONE_CONFIG": "config",\n    "COSTFLOW_RCLONE_CONFIG": "config",\n    "BACKUP_DIR": "backup",\n    "COSTFLOW_BACKUP_DIR": "backup",\n}\nDEFAULT_KEYS = frozenset(\n    {\n        "COSTFLOW_ONEDRIVE_REMOTE",\n        "COSTFLOW_RCLONE_REMOTE",\n        "COSTFLOW_RCLONE_CONFIG",\n        "RCLONE_CONFIG",\n        "COSTFLOW_BACKUP_DIR",\n    }\n)\nARTIFACT = re.compile(\n    r"costflow-\\d{8}(?:-[A-Za-z0-9-]{1,70})?\\.(?:dump(?:\\.(?:zst|gz))?|sql(?:\\.(?:zst|gz))?)\\Z"\n)\nMAX_FILE = 131072\nMAX_CONFIG = 65536\nMAX_TEXT = 1048576\nMAX_DIRECTORY = 512\nMAX_ENTRIES = 2048\nMAX_OUTPUT = 8192\n\n\nSTAGES = frozenset(\n    {\n        "startup",\n        "runtime",\n        "home_identity",\n        "script_discovery",\n        "script_read",\n        "system_cron",\n        "cron_spool_stat_only",\n        "rclone_config",\n        "backup_metadata",\n        "owner_completion",\n        "output",\n        "delivery_runtime",\n        "delivery_binary",\n        "delivery_staging",\n        "unspecified",\n    }\n)\nCATEGORIES = frozenset(\n    {\n        "fixed_entry",\n        "runtime_stdlib",\n        "runtime_interpreter",\n        "runtime_binary",\n        "runtime_source",\n        "runtime_os_release",\n        "fixed_ancestor",\n        "ubuntu_home",\n        "known_script",\n        "script_ancestor",\n        "system_cron_directory",\n        "system_cron_file",\n        "cron_spool_parent",\n        "cron_spool_root",\n        "cron_spool_ubuntu",\n        "rclone_config",\n        "rclone_ancestor",\n        "backup_directory",\n        "backup_artifact",\n        "checksum_sidecar",\n        "owner_completion_record",\n        "owner_completion_ancestor",\n        "scope_path",\n        "not_reported",\n    }\n)\nREASONS = frozenset(\n    {\n        "owner_not_allowed",\n        "group_or_other_writable",\n        "private_group_or_other_access",\n        "ordinary_directory_required",\n        "ordinary_file_required",\n        "single_link_required",\n        "home_uid_drift",\n        "home_directory_invalid",\n        "cron_parent_identity_drift",\n        "cron_leaf_identity_drift",\n        "unavailable",\n        "not_reported",\n    }\n)\n\n\ndef path_category(path, stage):\n    if path == CRON_SPOOL:\n        return "cron_spool_parent"\n    if path in {CRON_SPOOL + "/root", CRON_SPOOL + "/ubuntu"}:\n        return "cron_spool_" + PurePosixPath(path).name\n    if path == "/home/ubuntu":\n        return "ubuntu_home"\n    if path in KNOWN_SCRIPTS:\n        return "known_script"\n    if path in CONFIGS:\n        return "rclone_config"\n    if path == METADATA:\n        return "owner_completion_record"\n    if path == "/usr/bin/python3.10":\n        return "runtime_interpreter"\n    if path in {"/usr/bin/env", "/usr/bin/timeout"}:\n        return "runtime_binary"\n    if path == "/usr/lib/os-release":\n        return "runtime_os_release"\n    if path.startswith(ENTRY_PREFIX):\n        return "runtime_source"\n    if path.startswith("/usr/lib/python3.10/"):\n        return "runtime_stdlib"\n    if path == "/etc/cron.d":\n        return "system_cron_directory"\n    if path.startswith("/etc/cron.d/"):\n        return "system_cron_file"\n    if path in BACKUPS or path in {"/opt/costflow/backups", "/home/ubuntu/backups"}:\n        return "backup_directory"\n    if ARTIFACT.fullmatch(PurePosixPath(path).name):\n        return "backup_artifact"\n    if path.endswith(".sha256"):\n        return "checksum_sidecar"\n    return {\n        "script_discovery": "script_ancestor",\n        "script_read": "script_ancestor",\n        "rclone_config": "rclone_ancestor",\n        "owner_completion": "owner_completion_ancestor",\n    }.get(stage, "fixed_ancestor")\n\n\nclass ProbeError(Exception):\n    """Fixed codes only; never serialize exception details or input bytes."""\n\n    def __init__(\n        self,\n        code,\n        *,\n        stage="unspecified",\n        category="not_reported",\n        reason="not_reported",\n        info=None,\n        owners=(),\n    ):\n        allowed = {\n            "deadline_exceeded",\n            "unsafe_ownership_or_mode",\n            "ordinary_path_required",\n            "single_link_required",\n            "fixed_scope_path_required",\n            "input_limit_exceeded",\n            "input_file_limit_exceeded",\n            "directory_observation_limit",\n            "input_changed_during_read",\n            "metadata_encoding_invalid",\n            "metadata_traversal_limit",\n            "duplicate_selected_remote",\n            "duplicate_remote_type",\n            "remote_type_invalid",\n            "script_count_limit",\n            "cron_count_limit",\n            "job_count_limit",\n            "completion_metadata_invalid",\n            "declared_path_count_limit",\n            "untrusted_python_path",\n            "untrusted_python_module",\n            "temporary_source_hash_mismatch",\n            "ubuntu_2204_required",\n            "host_namespace_required",\n            "output_limit_exceeded",\n            "local_metadata_unavailable",\n            "temporary_fixed_entry_required",\n            "ubuntu_python310_required",\n            "isolated_interpreter_required",\n            "owner_root_execution_required",\n            "unsafe_startup_environment",\n        }\n        super().__init__(code if code in allowed else "local_metadata_unavailable")\n        stage = stage if stage in STAGES else "unspecified"\n        category = category if category in CATEGORIES else "not_reported"\n        reason = reason if reason in REASONS else "not_reported"\n        self.diagnostic = {\n            "stage": stage,\n            "path_category": category,\n            "reason": reason,\n            "issue_id": stage + "." + category + "." + reason,\n        }\n        if info is not None:\n            self.diagnostic["observed"] = {\n                "uid": int(info.st_uid),\n                "gid": int(info.st_gid),\n                "mode": format(stat.S_IMODE(info.st_mode), "04o"),\n                "links": int(info.st_nlink),\n                "type": "directory"\n                if stat.S_ISDIR(info.st_mode)\n                else "file"\n                if stat.S_ISREG(info.st_mode)\n                else "symlink"\n                if stat.S_ISLNK(info.st_mode)\n                else "other",\n            }\n            self.diagnostic["allowed_uids"] = sorted(owners)[:2]\n        if category == "cron_spool_parent":\n            self.diagnostic["expected"] = {\n                "uid": CRON_ROOT_UID,\n                "gid": CRON_GID,\n                "mode": "1730",\n                "type": "directory",\n            }\n        elif category in {"cron_spool_root", "cron_spool_ubuntu"}:\n            self.diagnostic["expected"] = {\n                "uid": CRON_ROOT_UID if category.endswith("root") else HOME_UID,\n                "gid": CRON_GID,\n                "mode": "0600",\n                "type": "file",\n                "links": 1,\n            }\n\n\nclass LocalView:\n    """Descriptor-relative, no-symlink reads. Alternate root is test API only."""\n\n    def __init__(self, root="/", owners=(0,), seconds=35):\n        self.root = root\n        self.owners = frozenset(owners)\n        self.deadline = time.monotonic() + seconds\n        self.text_bytes = 0\n        self.entries = 0\n        self.stage = "runtime"\n\n    def error(self, code, path="", reason="not_reported", info=None):\n        return ProbeError(\n            code,\n            stage=self.stage,\n            category=path_category(path, self.stage),\n            reason=reason,\n            info=info,\n            owners=self.owners,\n        )\n\n    def budget(self):\n        if time.monotonic() > self.deadline:\n            raise ProbeError("deadline_exceeded")\n\n    def safe(self, info, directory=False, private=False, path=""):\n        if info.st_uid not in self.owners:\n            raise self.error("unsafe_ownership_or_mode", path, "owner_not_allowed", info)\n        if info.st_mode & (0o077 if private else 0o022):\n            raise self.error(\n                "unsafe_ownership_or_mode",\n                path,\n                "private_group_or_other_access" if private else "group_or_other_writable",\n                info,\n            )\n        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):\n            raise self.error(\n                "ordinary_path_required",\n                path,\n                "ordinary_directory_required" if directory else "ordinary_file_required",\n                info,\n            )\n        if not directory and info.st_nlink != 1:\n            raise self.error("single_link_required", path, "single_link_required", info)\n\n    def directory(self, path):\n        self.budget()\n        parsed = PurePosixPath(path)\n        if not parsed.is_absolute() or ".." in parsed.parts:\n            raise ProbeError("fixed_scope_path_required")\n        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK\n        fd = None\n        current_path = PurePosixPath("/")\n        try:\n            fd = os.open(self.root, flags)\n            self.safe(os.fstat(fd), directory=True, path="/")\n            for part in parsed.parts[1:]:\n                self.budget()\n                current_path /= part\n                child = os.open(part, flags, dir_fd=fd)\n                os.close(fd)\n                fd = child\n                self.safe(os.fstat(fd), directory=True, path=str(current_path))\n            return fd\n        except FileNotFoundError:\n            if fd is not None:\n                os.close(fd)\n            raise\n        except OSError:\n            if fd is not None:\n                os.close(fd)\n            raise self.error(\n                "local_metadata_unavailable", str(current_path), "unavailable"\n            ) from None\n        except BaseException:\n            if fd is not None:\n                os.close(fd)\n            raise\n\n    def info(self, path, private=False):\n        parent, name = str(PurePosixPath(path).parent), PurePosixPath(path).name\n        fd = self.directory(parent)\n        try:\n            info = os.stat(name, dir_fd=fd, follow_symlinks=False)\n            self.safe(info, private=private, path=path)\n            return info\n        except FileNotFoundError:\n            raise\n        except OSError:\n            raise self.error("local_metadata_unavailable", path, "unavailable") from None\n        finally:\n            os.close(fd)\n\n    def read(self, path, limit=MAX_FILE, private=False):\n        self.budget()\n        parsed = PurePosixPath(path)\n        parent = self.directory(str(parsed.parent))\n        fd = None\n        try:\n            fd = os.open(parsed.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)\n            before = os.fstat(fd)\n            self.safe(before, private=private, path=path)\n            if before.st_size > limit:\n                raise self.error("input_file_limit_exceeded", path, info=before)\n            data = bytearray()\n            while True:\n                self.budget()\n                chunk = os.read(fd, min(4096, limit + 1 - len(data)))\n                if not chunk:\n                    break\n                data.extend(chunk)\n                self.text_bytes += len(chunk)\n                if self.text_bytes > MAX_TEXT:\n                    raise ProbeError("input_limit_exceeded")\n                if len(data) > limit:\n                    raise self.error("input_file_limit_exceeded", path, info=before)\n            after = os.fstat(fd)\n            current = os.stat(parsed.name, dir_fd=parent, follow_symlinks=False)\n\n            def signature(value):\n                return (\n                    value.st_dev,\n                    value.st_ino,\n                    value.st_size,\n                    value.st_mtime_ns,\n                    value.st_ctime_ns,\n                )\n\n            if signature(before) != signature(after) or signature(after) != signature(current):\n                raise ProbeError("input_changed_during_read")\n            try:\n                return bytes(data).decode("utf-8", errors="strict")\n            except UnicodeError:\n                raise ProbeError("metadata_encoding_invalid") from None\n        except FileNotFoundError:\n            raise\n        except OSError:\n            raise self.error("local_metadata_unavailable", path, "unavailable") from None\n        finally:\n            if fd is not None:\n                os.close(fd)\n            os.close(parent)\n\n    def listing(self, path):\n        fd = self.directory(path)\n        rows = []\n        try:\n            with os.scandir(fd) as entries:\n                for entry in entries:\n                    self.budget()\n                    self.entries += 1\n                    if len(rows) >= MAX_DIRECTORY or self.entries > MAX_ENTRIES:\n                        raise ProbeError("metadata_traversal_limit")\n                    rows.append((entry.name, entry.stat(follow_symlinks=False)))\n            return sorted(rows, key=lambda row: row[0])\n        except FileNotFoundError:\n            raise\n        except OSError:\n            raise self.error("local_metadata_unavailable", path, "unavailable") from None\n        finally:\n            os.close(fd)\n\n\ndef _configuration_path(value):\n    if value in CONFIGS:\n        return True\n    path = PurePosixPath(value)\n    if (\n        path.name != "rclone.conf"\n        or ".." in path.parts\n        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None\n    ):\n        return False\n    for root in ROOTS[:2]:\n        if path.is_relative_to(root):\n            parents = path.relative_to(root).parts[:-1]\n            return len(parents) <= 2 and all(\n                part in {"config", "rclone", ".config", "supabase"} for part in parents\n            )\n    return False\n\n\ndef _backup_path(value):\n    path = PurePosixPath(value)\n    if (\n        path.name != "backups"\n        or ".." in path.parts\n        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None\n    ):\n        return False\n    for root in ROOTS:\n        if path.is_relative_to(root):\n            parents = path.relative_to(root).parts[:-1]\n            if root == "/home/ubuntu" and parents and CHILD.fullmatch(parents[0]) is None:\n                return False\n            return len(parents) <= 2 and all(\n                part in DIRECTORIES or CHILD.fullmatch(part) for part in parents\n            )\n    return False\n\n\ndef declarations(text):\n    result = {"routes": [], "config_paths": [], "backup_roots": [], "unresolved": False}\n    seen = set()\n    for line in text.splitlines():\n        key_match = re.match(r"\\s*(?:export\\s+)?([A-Z_]+)=", line)\n        if key_match and key_match[1] in KEYS and len(line) > 300:\n            result["unresolved"] = True\n            continue\n        match = re.fullmatch(r"\\s*(?:export\\s+)?([A-Z_]+)=(.{0,256})\\s*", line)\n        if key_match and key_match[1] in KEYS and match is None:\n            result["unresolved"] = True\n        if not match or match[1] not in KEYS:\n            continue\n        key, value = match[1], match[2].strip()\n        if key in seen:\n            result["unresolved"] = True\n            continue\n        seen.add(key)\n        if value[:1] in {"\'", \'"\'} and value[-1:] == value[:1]:\n            value = value[1:-1]\n        default = re.fullmatch(r"\\$\\{([A-Z_]+):-([^{}]*)\\}", value)\n        origin = "literal_declaration"\n        if default:\n            if default[1] not in DEFAULT_KEYS:\n                result["unresolved"] = True\n                continue\n            value, origin = default[2], "default_not_effective_environment"\n        kind = KEYS[key]\n        if kind == "route":\n            route = re.fullmatch(\n                r"([A-Za-z][A-Za-z0-9_-]{0,31}):(CostFlowBackups|costflow-backups)(?:/(hourly|daily))?",\n                value,\n            )\n            if route:\n                item = {\n                    "alias": route[1],\n                    "prefix": route[2] + ("/" + route[3] if route[3] else ""),\n                    "origin": origin,\n                }\n                if item not in result["routes"]:\n                    result["routes"].append(item)\n            else:\n                result["unresolved"] = True\n        elif kind == "config" and _configuration_path(value):\n            if value not in result["config_paths"]:\n                result["config_paths"].append(value)\n        elif kind == "backup" and _backup_path(value):\n            if value not in result["backup_roots"]:\n                result["backup_roots"].append(value)\n        else:\n            result["unresolved"] = True\n    return result\n\n\ndef remote_types(text, aliases):\n    """Only section alias + backend type. Discard every other key/value line."""\n    selected = {}\n    section = None\n    seen_sections = set()\n    for line in text.splitlines():\n        header = re.fullmatch(r"\\s*\\[([^\\]\\r\\n]{1,64})\\]\\s*", line)\n        if header:\n            section = header[1] if header[1] in aliases else None\n            if section is not None:\n                if section in seen_sections:\n                    raise ProbeError("duplicate_selected_remote")\n                seen_sections.add(section)\n                selected[section] = "unknown"\n            continue\n        if section is None:\n            continue\n        value = re.fullmatch(r"\\s*type\\s*=\\s*([a-z]{1,20})\\s*", line)\n        if value:\n            if selected[section] != "unknown":\n                raise ProbeError("duplicate_remote_type")\n            selected[section] = (\n                value[1] if value[1] in {"onedrive", "crypt", "alias", "local"} else "unsupported"\n            )\n        elif re.match(r"\\s*type\\s*=", line):\n            raise ProbeError("remote_type_invalid")\n    return [{"alias": name, "type": selected[name]} for name in sorted(selected)]\n\n\ndef _cron_spool_metadata(view):\n    """Validate only the observed spool shape; never open cron leaf contents.\n\n    No writable-parent exception is added to LocalView. Only this fixed\n    metadata-only branch may inspect root:112/1730 and its two known leaves.\n    A drift is visible but cannot suppress useful static backup metadata.\n    """\n    result = {\n        "policy": "fixed_stat_only_no_cron_spool_content",\n        "coverage": "unknown",\n        "flags": ["not_atomic_snapshot"],\n        "status": "unqualified",\n        "content_read": False,\n        "job_routing_verified": False,\n        "files": [],\n    }\n    root_view = LocalView(\n        root=view.root, owners=(CRON_ROOT_UID,), seconds=max(0, view.deadline - time.monotonic())\n    )\n    root_view.stage = "cron_spool_stat_only"\n    parent_fd = spool_fd = None\n    before = None\n\n    def signature(info):\n        return (\n            info.st_dev,\n            info.st_ino,\n            info.st_uid,\n            info.st_gid,\n            info.st_mode,\n            info.st_mtime_ns,\n            info.st_ctime_ns,\n        )\n\n    try:\n        parent_fd = root_view.directory("/var/spool/cron")\n        root_view.budget()\n        spool_fd = os.open(\n            "crontabs",\n            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,\n            dir_fd=parent_fd,\n        )\n        before = os.fstat(spool_fd)\n        if (\n            not stat.S_ISDIR(before.st_mode)\n            or before.st_uid != CRON_ROOT_UID\n            or before.st_gid != CRON_GID\n            or stat.S_IMODE(before.st_mode) != 0o1730\n        ):\n            raise ProbeError(\n                "unsafe_ownership_or_mode",\n                stage="cron_spool_stat_only",\n                category="cron_spool_parent",\n                reason="cron_parent_identity_drift",\n                info=before,\n                owners=(CRON_ROOT_UID,),\n            )\n        result["parent"] = {\n            "uid": before.st_uid,\n            "gid": before.st_gid,\n            "mode": format(stat.S_IMODE(before.st_mode), "04o"),\n        }\n        for name, uid in (("root", CRON_ROOT_UID), ("ubuntu", HOME_UID)):\n            root_view.budget()\n            try:\n                info = os.stat(name, dir_fd=spool_fd, follow_symlinks=False)\n            except FileNotFoundError:\n                result["files"].append({"user": name, "status": "absent", "content_read": False})\n                continue\n            if (\n                not stat.S_ISREG(info.st_mode)\n                or info.st_nlink != 1\n                or info.st_uid != uid\n                or info.st_gid != CRON_GID\n                or stat.S_IMODE(info.st_mode) != 0o600\n            ):\n                raise ProbeError(\n                    "unsafe_ownership_or_mode",\n                    stage="cron_spool_stat_only",\n                    category="cron_spool_" + name,\n                    reason="cron_leaf_identity_drift",\n                    info=info,\n                    owners=(uid,),\n                )\n            result["files"].append(\n                {\n                    "user": name,\n                    "status": "metadata_only",\n                    "uid": info.st_uid,\n                    "gid": info.st_gid,\n                    "mode": "0600",\n                    "content_read": False,\n                }\n            )\n        current = os.stat("crontabs", dir_fd=parent_fd, follow_symlinks=False)\n        if signature(before) != signature(os.fstat(spool_fd)) or signature(before) != signature(\n            current\n        ):\n            raise root_view.error("input_changed_during_read", CRON_SPOOL)\n        result["status"] = "metadata_only"\n    except FileNotFoundError:\n        result["status"] = "absent"\n    except ProbeError as error:\n        if str(error) == "deadline_exceeded":\n            raise\n        result.update(error=str(error), diagnostic=error.diagnostic)\n    except OSError:\n        result.update(\n            error="local_metadata_unavailable",\n            diagnostic={\n                "stage": "cron_spool_stat_only",\n                "path_category": "cron_spool_parent",\n                "reason": "unavailable",\n                "issue_id": "cron_spool_stat_only.cron_spool_parent.unavailable",\n            },\n        )\n    finally:\n        for fd in (spool_fd, parent_fd):\n            if fd is not None:\n                os.close(fd)\n    return result\n\n\ndef _timestamp(seconds):\n    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 -- Ubuntu Python 3.10\n\n\ndef _fatal_optional(error):\n    # Resource and deadline limits are still mandatory, never soft failures.\n    if str(error) in {\n        "deadline_exceeded",\n        "input_limit_exceeded",\n        "metadata_traversal_limit",\n        "output_limit_exceeded",\n    }:\n        raise error\n\n\ndef _optional_error(error, view, path):\n    if isinstance(error, ProbeError):\n        _fatal_optional(error)\n        if error.diagnostic["stage"] == "unspecified":\n            error = view.error(str(error), path)\n        return {\n            "status": "observation_limit"\n            if str(error) == "directory_observation_limit"\n            else "unsafe_unread"\n            if str(error)\n            in {"unsafe_ownership_or_mode", "ordinary_path_required", "single_link_required"}\n            else "unavailable",\n            "error": str(error),\n            "diagnostic": error.diagnostic,\n        }\n    if isinstance(error, FileNotFoundError):\n        return {"status": "absent"}\n    error = view.error("local_metadata_unavailable", path, "unavailable")\n    return {"status": "unavailable", "error": str(error), "diagnostic": error.diagnostic}\n\n\ndef _content_metadata(view, path, private=False):\n    record = {"path": path, "status": "unavailable", "content_read": False, "coverage": "unknown"}\n    prior_bytes = view.text_bytes\n    try:\n        info = view.info(path, private=private)\n        content = view.read(path, MAX_CONFIG if private else MAX_FILE, private=private)\n        if _stat_signature(info) != _stat_signature(view.info(path, private=private)):\n            raise view.error("input_changed_during_read", path)\n        record.update(\n            status="observed_content_metadata",\n            content_read=True,\n            uid=info.st_uid,\n            gid=info.st_gid,\n            mode=format(stat.S_IMODE(info.st_mode), "04o"),\n        )\n        return record, content\n    except (ProbeError, OSError) as error:\n        record.update(\n            _optional_error(error, view, path), content_read=view.text_bytes > prior_bytes\n        )\n        return record, None\n\n\ndef _stat_signature(info):\n    return (\n        info.st_dev,\n        info.st_ino,\n        info.st_uid,\n        info.st_gid,\n        info.st_mode,\n        info.st_nlink,\n        info.st_size,\n        info.st_mtime_ns,\n        info.st_ctime_ns,\n    )\n\n\ndef _stat_metadata(view, fd, name, path):\n    # The directory has passed the ordinary strict ancestor policy. These two\n    # no-follow leaf stats authorize neither opening content nor trusting it.\n    record = {\n        "status": "unavailable",\n        "content_read": False,\n        "coverage": "unknown",\n        "flags": ["untrusted_stat_only", "not_atomic_snapshot"],\n        "stat_pair_match": None,\n    }\n    try:\n        view.budget()\n        before = os.stat(name, dir_fd=fd, follow_symlinks=False)\n        kind = (\n            "file"\n            if stat.S_ISREG(before.st_mode)\n            else "symlink"\n            if stat.S_ISLNK(before.st_mode)\n            else "other"\n        )\n        record.update(\n            status="observed_stat_only",\n            uid=before.st_uid,\n            gid=before.st_gid,\n            mode=format(stat.S_IMODE(before.st_mode), "04o"),\n            links=before.st_nlink,\n            type=kind,\n            bytes=before.st_size,\n        )\n        try:\n            record["mtime_utc"] = _timestamp(before.st_mtime)\n        except (ValueError, OverflowError, OSError):\n            record["mtime_utc"] = None\n            record["flags"].append("timestamp_unavailable")\n        if before.st_uid not in view.owners:\n            record["flags"].append("owner_not_allowed_for_content")\n        if before.st_mode & 0o022:\n            record["flags"].append("group_or_other_writable")\n        if kind != "file":\n            record["flags"].append("not_regular_file")\n        if before.st_nlink != 1:\n            record["flags"].append("multiple_links")\n        view.budget()\n        after = os.stat(name, dir_fd=fd, follow_symlinks=False)\n        record["stat_pair_match"] = _stat_signature(before) == _stat_signature(after)\n        if not record["stat_pair_match"]:\n            record["flags"].append("changed_during_observation")\n        return record, before\n    except FileNotFoundError:\n        record["status"] = "disappeared" if "uid" in record else "absent"\n        if "uid" in record:\n            record["flags"].append("changed_during_observation")\n    except ProbeError as error:\n        _fatal_optional(error)\n        record.update(error=str(error), diagnostic=error.diagnostic)\n    except OSError:\n        error = view.error("local_metadata_unavailable", path, "unavailable")\n        record.update(status="unavailable", error=str(error), diagnostic=error.diagnostic)\n        if "uid" in record:\n            record["flags"].append("stat_comparison_unavailable")\n    return record, None\n\n\ndef _backups(view, paths):\n    view.stage = "backup_metadata"\n    result = []\n    for path in sorted(paths):\n        record = {\n            "directory": path,\n            "status": "unavailable",\n            "coverage": "unknown",\n            "scan_complete": False,\n            "directory_pair_match": None,\n            "entries_scanned": 0,\n            "matching_name_count": 0,\n            "observed_regular_count": 0,\n            "observed_regular_bytes": 0,\n            "issue_counts": {},\n            "latest": [],\n            "omitted_detail_rows": 0,\n        }\n        fd = None\n        try:\n            fd = view.directory(path)\n            before = os.fstat(fd)\n            candidates = []\n            with os.scandir(fd) as entries:\n                for entry in entries:\n                    view.budget()\n                    if record["entries_scanned"] >= MAX_DIRECTORY:\n                        raise view.error("directory_observation_limit", path)\n                    record["entries_scanned"] += 1\n                    view.entries += 1\n                    if view.entries > MAX_ENTRIES:\n                        raise ProbeError("metadata_traversal_limit")\n                    if not ARTIFACT.fullmatch(entry.name):\n                        continue\n                    record["matching_name_count"] += 1\n                    observed, info = _stat_metadata(view, fd, entry.name, path + "/" + entry.name)\n                    for issue in observed["flags"]:\n                        if issue not in {"untrusted_stat_only", "not_atomic_snapshot"}:\n                            record["issue_counts"][issue] = record["issue_counts"].get(issue, 0) + 1\n                    if observed["status"] != "observed_stat_only":\n                        issue = "stat_" + observed["status"]\n                        record["issue_counts"][issue] = record["issue_counts"].get(issue, 0) + 1\n                    if info is not None and stat.S_ISREG(info.st_mode):\n                        record["observed_regular_count"] += 1\n                        record["observed_regular_bytes"] += info.st_size\n                    observed.update(key=entry.name, hash_verified=False, completion_verified=False)\n                    candidates.append(\n                        (info.st_mtime_ns if info is not None else -1, entry.name, observed)\n                    )\n            for _mtime, name, observed in sorted(candidates, reverse=True)[:2]:\n                sidecar, _info = _stat_metadata(\n                    view, fd, name + ".sha256", path + "/" + name + ".sha256"\n                )\n                for issue in sidecar["flags"] + (\n                    [sidecar["status"]] if sidecar["status"] != "observed_stat_only" else []\n                ):\n                    if issue not in {"untrusted_stat_only", "not_atomic_snapshot"}:\n                        key = "checksum_" + issue\n                        record["issue_counts"][key] = record["issue_counts"].get(key, 0) + 1\n                # Sidecar content is also unread in V3; its hash assertion is\n                # unknown, regardless of mode, existence or numeric identity.\n                observed["checksum_metadata"] = sidecar\n                observed["recorded_sha256_assertion"] = None\n                record["latest"].append(observed)\n            current = view.directory(path)\n            try:\n                record["directory_pair_match"] = (\n                    _stat_signature(before)\n                    == _stat_signature(os.fstat(fd))\n                    == _stat_signature(os.fstat(current))\n                )\n            finally:\n                os.close(current)\n            record.update(status="observed_stat_only", scan_complete=True)\n            if not record["directory_pair_match"]:\n                record["issue_counts"]["directory_changed_during_observation"] = 1\n        except (ProbeError, OSError) as error:\n            record.update(_optional_error(error, view, path))\n        finally:\n            if fd is not None:\n                os.close(fd)\n        result.append(record)\n    return result\n\n\ndef collect(view):\n    scripts = []\n    for path in KNOWN_SCRIPTS:\n        view.stage = "script_read"\n        record, content = _content_metadata(view, path)\n        record.update(sha256=None, declarations=None)\n        if content is not None:\n            try:\n                record.update(\n                    sha256=hashlib.sha256(content.encode()).hexdigest(),\n                    declarations=declarations(content),\n                )\n            except ProbeError as error:\n                record.update(_optional_error(error, view, path))\n        scripts.append(record)\n    aliases = {\n        route["alias"]\n        for item in scripts\n        if item["declarations"] is not None\n        for route in item["declarations"]["routes"]\n    }\n    configs = []\n    for path in CONFIGS:\n        view.stage = "rclone_config"\n        record, content = _content_metadata(view, path, private=True)\n        record.update(\n            selected_remote_types=[], encrypted_configuration=None, credential_values_returned=False\n        )\n        if content is not None:\n            try:\n                encrypted = content.startswith("RCLONE_ENCRYPT_V0:")\n                record.update(\n                    selected_remote_types=[] if encrypted else remote_types(content, aliases),\n                    encrypted_configuration=encrypted,\n                )\n            except ProbeError as error:\n                record.update(_optional_error(error, view, path))\n        configs.append(record)\n    spool = _cron_spool_metadata(view)\n    backups = _backups(view, BACKUPS)\n    return {\n        "schema": SCHEMA,\n        "instance_id": INSTANCE,\n        "probe_sha256": getattr(view, "source_sha256", None),\n        "status": "partial_observation",\n        "coverage": "unknown",\n        "output_detail_truncated": False,\n        "observed_at": _timestamp(time.time()),\n        "scripts": scripts,\n        "configs": configs,\n        "matching_system_cron": [],\n        "cron_spool_metadata": spool,\n        "metadata_completeness": "bounded_optional_observations_only",\n        "backups": backups,\n        "prior_owner_completion_metadata": None,\n        "scope": {\n            "local_only": True,\n            "instance_identity_observed": False,\n            "runtime_preflight_verified": getattr(view, "source_sha256", None) is not None,\n            "subprocesses_started": 0,\n            "dump_contents_read": False,\n            "checksum_sidecar_contents_read": False,\n            "credential_values_returned": False,\n            "process_environment_values_read": False,\n            "nonsecret_route_declarations_only": True,\n            "fixed_observed_paths_only": True,\n            "declared_extra_paths_read": False,\n            "cron_spool_contents_read": False,\n            "system_cron_contents_read": False,\n            "owner_completion_contents_read": False,\n            "cron_job_routing_complete": False,\n            "remote_access_performed": False,\n            "writes_performed": False,\n            "effective_runtime_route_verified": False,\n            "production_restore_accepted": False,\n            "transfer_performed": False,\n        },\n        "budget": {"entries_scanned": view.entries, "text_bytes_read": view.text_bytes},\n    }\n\n\ndef _render_observation(record):\n    # Retain every section, status and aggregate warning under the original\n    # stdout cap. Only artifact-detail rows may be omitted, visibly counted.\n    while True:\n        rendered = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\\n"\n        if len(rendered.encode()) <= MAX_OUTPUT:\n            return rendered\n        choices = [item for item in record["backups"] if item["latest"]]\n        if not choices:\n            raise ProbeError("output_limit_exceeded")\n        item = max(choices, key=lambda row: len(row["latest"]))\n        item["latest"].pop()\n        item["omitted_detail_rows"] += 1\n        record["output_detail_truncated"] = True\n\n\ndef _resource_limits():\n    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))\n    resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))\n    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))\n    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))\n\n\ndef _preflight():\n    error = _startup_error()\n    if error:\n        raise ProbeError(error)\n    if os.getuid() != 0 or os.geteuid() != 0:\n        raise ProbeError("owner_root_execution_required")\n    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):\n        raise ProbeError("unsafe_startup_environment")\n    os.environ.clear()\n    os.chdir("/")\n    entry = LocalView()\n    # Runtime and imports use the same isolated Ubuntu contract as host inventory.\n    if not set(sys.path) <= {\n        "/usr/lib/python310.zip",\n        "/usr/lib/python3.10",\n        "/usr/lib/python3.10/lib-dynload",\n    }:\n        raise ProbeError("untrusted_python_path")\n    for module in tuple(sys.modules.values()):\n        origin = getattr(module, "__file__", None)\n        if origin and module is not sys.modules.get("__main__"):\n            if not PurePosixPath(origin).is_relative_to("/usr/lib/python3.10"):\n                raise ProbeError("untrusted_python_module")\n            entry.info(origin)\n    source = entry.read(__file__)\n    if hashlib.sha256(source.encode()).hexdigest() != _entry_digest():\n        raise ProbeError("temporary_source_hash_mismatch")\n    entry.info("/usr/bin/python3.10")\n    release = entry.read("/usr/lib/os-release", 4096)\n    if not re.search(r"^ID=ubuntu$", release, re.M) or not re.search(\n        r\'^VERSION_ID="22\\.04"$\', release, re.M\n    ):\n        raise ProbeError("ubuntu_2204_required")\n    with open("/proc/1/comm", encoding="ascii") as handle:\n        if handle.read(256).strip() != "systemd":\n            raise ProbeError("host_namespace_required")\n    if os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino:\n        raise ProbeError("host_namespace_required")\n    _resource_limits()\n    entry.stage = "home_identity"\n    owners = {0}\n    try:\n        parent = entry.directory("/home")\n        try:\n            home = os.stat("ubuntu", dir_fd=parent, follow_symlinks=False)\n            if not stat.S_ISDIR(home.st_mode) or home.st_mode & 0o022 or home.st_uid != HOME_UID:\n                raise ProbeError(\n                    "unsafe_ownership_or_mode",\n                    stage="home_identity",\n                    category="ubuntu_home",\n                    reason="home_uid_drift"\n                    if home.st_uid != HOME_UID\n                    else "home_directory_invalid",\n                    info=home,\n                    owners=(HOME_UID,),\n                )\n            owners.add(home.st_uid)\n        finally:\n            os.close(parent)\n    except FileNotFoundError:\n        raise ProbeError(\n            "local_metadata_unavailable",\n            stage="home_identity",\n            category="ubuntu_home",\n            reason="unavailable",\n        ) from None\n    view = LocalView(owners=owners)\n    view.source_sha256 = _entry_digest()\n    return view\n\n\ndef main():\n    def deadline(_signum, _frame):\n        raise ProbeError("deadline_exceeded")\n\n    try:\n        signal.signal(signal.SIGALRM, deadline)\n        signal.setitimer(signal.ITIMER_REAL, 37)\n        record = collect(_preflight())\n        rendered = _render_observation(record)\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        sys.stdout.write(rendered)\n        return 0\n    except ProbeError as error:\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        _blocked(str(error), error.diagnostic)\n        return 1\n    except Exception:\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        _blocked("local_metadata_unavailable", ProbeError("local_metadata_unavailable").diagnostic)\n        return 1\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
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

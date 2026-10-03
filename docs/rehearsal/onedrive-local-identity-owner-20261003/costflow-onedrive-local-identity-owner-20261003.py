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
SUPPORT_SOURCE = b'"""Temporary, no-argument LOCAL backup metadata probe for Ubuntu Python 3.10.\n\nPreparation only: repository entry refuses execution. An owner-approved copy\nmust live at /run/costflow-backup-metadata-<its SHA256>/probe.py, root-owned.\nNo subprocess, network, rclone execution, dump reads, writes or permission changes.\n"""\n\nimport sys\n\nSCHEMA = "costflow.local_backup_metadata.v3"\nINSTANCE = "lhins-aj1j9uqu"\nENTRY_PREFIX = "/run/costflow-backup-metadata-"\n\n\ndef _entry_digest():\n    entry = __file__\n    if not entry.startswith(ENTRY_PREFIX) or not entry.endswith("/probe.py"):\n        return None\n    digest = entry[len(ENTRY_PREFIX) : -len("/probe.py")]\n    return digest if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) else None\n\n\ndef _startup_error():\n    if _entry_digest() is None or sys.argv != [__file__]:\n        return "temporary_fixed_entry_required"\n    if sys.platform != "linux" or sys.executable != "/usr/bin/python3.10":\n        return "ubuntu_python310_required"\n    if sys.version_info[:2] != (3, 10):\n        return "ubuntu_python310_required"\n    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):\n        return "isolated_interpreter_required"\n    return None\n\n\ndef _blocked(code, diagnostic=None):\n    if diagnostic is None:\n        sys.stdout.write(\n            \'{"schema":"\'\n            + SCHEMA\n            + \'","status":"blocked","error":"\'\n            + code\n            + \'","diagnostic":{"stage":"startup","path_category":"fixed_entry"}}\\n\'\n        )\n    else:\n        sys.stdout.write(\n            json.dumps(\n                {"schema": SCHEMA, "status": "blocked", "error": code, "diagnostic": diagnostic},\n                separators=(",", ":"),\n            )\n            + "\\n"\n        )\n\n\nif __name__ == "__main__":\n    _error = _startup_error()\n    if _error:\n        _blocked(_error)\n        raise SystemExit(1)\n\nimport os  # noqa: E402\n\nif __name__ == "__main__":\n    if os.getuid() != 0 or os.geteuid() != 0:\n        _blocked("owner_root_execution_required")\n        raise SystemExit(1)\n    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):\n        _blocked("unsafe_startup_environment")\n        raise SystemExit(1)\n    os.environ.clear()\n    os.chdir("/")\n\nimport hashlib  # noqa: E402\nimport json  # noqa: E402\nimport re  # noqa: E402\nimport resource  # noqa: E402\nimport signal  # noqa: E402\nimport stat  # noqa: E402\nimport time  # noqa: E402\nfrom datetime import datetime, timezone  # noqa: E402\nfrom pathlib import PurePosixPath  # noqa: E402\n\nROOTS = ("/opt/costflow", "/home/ubuntu")\nKNOWN_SCRIPTS = (\n    "/opt/costflow/backup.sh",\n    "/opt/costflow/onedrive-upload.sh",\n    "/home/ubuntu/cf-backup.sh",\n)\nHOME_UID = 1000\nCRON_SPOOL = "/var/spool/cron/crontabs"\nCRON_GID = 112\nCRON_ROOT_UID = 0\nCHILD = re.compile(r"(?:costflow|supabase)(?:-[A-Za-z0-9_-]{1,70})?\\Z")\nDIRECTORIES = frozenset({"scripts", "admin_service", "config", "supabase"})\nCONFIGS = ("/home/ubuntu/.config/rclone/rclone.conf",)\nBACKUPS = (\n    "/opt/costflow/backups/hourly",\n    "/opt/costflow/backups/daily",\n    "/home/ubuntu/backups",\n)\nMETADATA = "/etc/costflow-host-inventory/recovery-metadata.json"\nKEYS = {\n    "REMOTE": "route",\n    "RCLONE_REMOTE": "route",\n    "COSTFLOW_ONEDRIVE_REMOTE": "route",\n    "COSTFLOW_RCLONE_REMOTE": "route",\n    "CFG": "config",\n    "RCLONE_CONFIG_FILE": "config",\n    "RCLONE_CONFIG": "config",\n    "COSTFLOW_RCLONE_CONFIG": "config",\n    "BACKUP_DIR": "backup",\n    "COSTFLOW_BACKUP_DIR": "backup",\n}\nDEFAULT_KEYS = frozenset(\n    {\n        "COSTFLOW_ONEDRIVE_REMOTE",\n        "COSTFLOW_RCLONE_REMOTE",\n        "COSTFLOW_RCLONE_CONFIG",\n        "RCLONE_CONFIG",\n        "COSTFLOW_BACKUP_DIR",\n    }\n)\nARTIFACT = re.compile(\n    r"costflow-\\d{8}(?:-[A-Za-z0-9-]{1,70})?\\.(?:dump(?:\\.(?:zst|gz))?|sql(?:\\.(?:zst|gz))?)\\Z"\n)\nMAX_FILE = 131072\nMAX_CONFIG = 65536\nMAX_TEXT = 1048576\nMAX_DIRECTORY = 512\nMAX_ENTRIES = 2048\nMAX_OUTPUT = 8192\n\n\nSTAGES = frozenset(\n    {\n        "startup",\n        "runtime",\n        "home_identity",\n        "script_discovery",\n        "script_read",\n        "system_cron",\n        "cron_spool_stat_only",\n        "rclone_config",\n        "backup_metadata",\n        "owner_completion",\n        "output",\n        "delivery_runtime",\n        "delivery_binary",\n        "delivery_staging",\n        "unspecified",\n    }\n)\nCATEGORIES = frozenset(\n    {\n        "fixed_entry",\n        "runtime_stdlib",\n        "runtime_interpreter",\n        "runtime_binary",\n        "runtime_source",\n        "runtime_os_release",\n        "fixed_ancestor",\n        "ubuntu_home",\n        "known_script",\n        "script_ancestor",\n        "system_cron_directory",\n        "system_cron_file",\n        "cron_spool_parent",\n        "cron_spool_root",\n        "cron_spool_ubuntu",\n        "rclone_config",\n        "rclone_ancestor",\n        "backup_directory",\n        "backup_artifact",\n        "checksum_sidecar",\n        "owner_completion_record",\n        "owner_completion_ancestor",\n        "scope_path",\n        "not_reported",\n    }\n)\nREASONS = frozenset(\n    {\n        "owner_not_allowed",\n        "group_or_other_writable",\n        "private_group_or_other_access",\n        "ordinary_directory_required",\n        "ordinary_file_required",\n        "single_link_required",\n        "home_uid_drift",\n        "home_directory_invalid",\n        "cron_parent_identity_drift",\n        "cron_leaf_identity_drift",\n        "unavailable",\n        "not_reported",\n    }\n)\n\n\ndef path_category(path, stage):\n    if path == CRON_SPOOL:\n        return "cron_spool_parent"\n    if path in {CRON_SPOOL + "/root", CRON_SPOOL + "/ubuntu"}:\n        return "cron_spool_" + PurePosixPath(path).name\n    if path == "/home/ubuntu":\n        return "ubuntu_home"\n    if path in KNOWN_SCRIPTS:\n        return "known_script"\n    if path in CONFIGS:\n        return "rclone_config"\n    if path == METADATA:\n        return "owner_completion_record"\n    if path == "/usr/bin/python3.10":\n        return "runtime_interpreter"\n    if path in {"/usr/bin/env", "/usr/bin/timeout"}:\n        return "runtime_binary"\n    if path == "/usr/lib/os-release":\n        return "runtime_os_release"\n    if path.startswith(ENTRY_PREFIX):\n        return "runtime_source"\n    if path.startswith("/usr/lib/python3.10/"):\n        return "runtime_stdlib"\n    if path == "/etc/cron.d":\n        return "system_cron_directory"\n    if path.startswith("/etc/cron.d/"):\n        return "system_cron_file"\n    if path in BACKUPS or path in {"/opt/costflow/backups", "/home/ubuntu/backups"}:\n        return "backup_directory"\n    if ARTIFACT.fullmatch(PurePosixPath(path).name):\n        return "backup_artifact"\n    if path.endswith(".sha256"):\n        return "checksum_sidecar"\n    return {\n        "script_discovery": "script_ancestor",\n        "script_read": "script_ancestor",\n        "rclone_config": "rclone_ancestor",\n        "owner_completion": "owner_completion_ancestor",\n    }.get(stage, "fixed_ancestor")\n\n\nclass ProbeError(Exception):\n    """Fixed codes only; never serialize exception details or input bytes."""\n\n    def __init__(\n        self,\n        code,\n        *,\n        stage="unspecified",\n        category="not_reported",\n        reason="not_reported",\n        info=None,\n        owners=(),\n    ):\n        allowed = {\n            "deadline_exceeded",\n            "unsafe_ownership_or_mode",\n            "ordinary_path_required",\n            "single_link_required",\n            "fixed_scope_path_required",\n            "input_limit_exceeded",\n            "input_file_limit_exceeded",\n            "directory_observation_limit",\n            "input_changed_during_read",\n            "metadata_encoding_invalid",\n            "metadata_traversal_limit",\n            "duplicate_selected_remote",\n            "duplicate_remote_type",\n            "remote_type_invalid",\n            "script_count_limit",\n            "cron_count_limit",\n            "job_count_limit",\n            "completion_metadata_invalid",\n            "declared_path_count_limit",\n            "untrusted_python_path",\n            "untrusted_python_module",\n            "temporary_source_hash_mismatch",\n            "ubuntu_2204_required",\n            "host_namespace_required",\n            "output_limit_exceeded",\n            "local_metadata_unavailable",\n            "temporary_fixed_entry_required",\n            "ubuntu_python310_required",\n            "isolated_interpreter_required",\n            "owner_root_execution_required",\n            "unsafe_startup_environment",\n        }\n        super().__init__(code if code in allowed else "local_metadata_unavailable")\n        stage = stage if stage in STAGES else "unspecified"\n        category = category if category in CATEGORIES else "not_reported"\n        reason = reason if reason in REASONS else "not_reported"\n        self.diagnostic = {\n            "stage": stage,\n            "path_category": category,\n            "reason": reason,\n            "issue_id": stage + "." + category + "." + reason,\n        }\n        if info is not None:\n            self.diagnostic["observed"] = {\n                "uid": int(info.st_uid),\n                "gid": int(info.st_gid),\n                "mode": format(stat.S_IMODE(info.st_mode), "04o"),\n                "links": int(info.st_nlink),\n                "type": "directory"\n                if stat.S_ISDIR(info.st_mode)\n                else "file"\n                if stat.S_ISREG(info.st_mode)\n                else "symlink"\n                if stat.S_ISLNK(info.st_mode)\n                else "other",\n            }\n            self.diagnostic["allowed_uids"] = sorted(owners)[:2]\n        if category == "cron_spool_parent":\n            self.diagnostic["expected"] = {\n                "uid": CRON_ROOT_UID,\n                "gid": CRON_GID,\n                "mode": "1730",\n                "type": "directory",\n            }\n        elif category in {"cron_spool_root", "cron_spool_ubuntu"}:\n            self.diagnostic["expected"] = {\n                "uid": CRON_ROOT_UID if category.endswith("root") else HOME_UID,\n                "gid": CRON_GID,\n                "mode": "0600",\n                "type": "file",\n                "links": 1,\n            }\n\n\nclass LocalView:\n    """Descriptor-relative, no-symlink reads. Alternate root is test API only."""\n\n    def __init__(self, root="/", owners=(0,), seconds=35):\n        self.root = root\n        self.owners = frozenset(owners)\n        self.deadline = time.monotonic() + seconds\n        self.text_bytes = 0\n        self.entries = 0\n        self.stage = "runtime"\n\n    def error(self, code, path="", reason="not_reported", info=None):\n        return ProbeError(\n            code,\n            stage=self.stage,\n            category=path_category(path, self.stage),\n            reason=reason,\n            info=info,\n            owners=self.owners,\n        )\n\n    def budget(self):\n        if time.monotonic() > self.deadline:\n            raise ProbeError("deadline_exceeded")\n\n    def safe(self, info, directory=False, private=False, path=""):\n        if info.st_uid not in self.owners:\n            raise self.error("unsafe_ownership_or_mode", path, "owner_not_allowed", info)\n        if info.st_mode & (0o077 if private else 0o022):\n            raise self.error(\n                "unsafe_ownership_or_mode",\n                path,\n                "private_group_or_other_access" if private else "group_or_other_writable",\n                info,\n            )\n        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):\n            raise self.error(\n                "ordinary_path_required",\n                path,\n                "ordinary_directory_required" if directory else "ordinary_file_required",\n                info,\n            )\n        if not directory and info.st_nlink != 1:\n            raise self.error("single_link_required", path, "single_link_required", info)\n\n    def directory(self, path):\n        self.budget()\n        parsed = PurePosixPath(path)\n        if not parsed.is_absolute() or ".." in parsed.parts:\n            raise ProbeError("fixed_scope_path_required")\n        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK\n        fd = None\n        current_path = PurePosixPath("/")\n        try:\n            fd = os.open(self.root, flags)\n            self.safe(os.fstat(fd), directory=True, path="/")\n            for part in parsed.parts[1:]:\n                self.budget()\n                current_path /= part\n                child = os.open(part, flags, dir_fd=fd)\n                os.close(fd)\n                fd = child\n                self.safe(os.fstat(fd), directory=True, path=str(current_path))\n            return fd\n        except FileNotFoundError:\n            if fd is not None:\n                os.close(fd)\n            raise\n        except OSError:\n            if fd is not None:\n                os.close(fd)\n            raise self.error(\n                "local_metadata_unavailable", str(current_path), "unavailable"\n            ) from None\n        except BaseException:\n            if fd is not None:\n                os.close(fd)\n            raise\n\n    def info(self, path, private=False):\n        parent, name = str(PurePosixPath(path).parent), PurePosixPath(path).name\n        fd = self.directory(parent)\n        try:\n            info = os.stat(name, dir_fd=fd, follow_symlinks=False)\n            self.safe(info, private=private, path=path)\n            return info\n        except FileNotFoundError:\n            raise\n        except OSError:\n            raise self.error("local_metadata_unavailable", path, "unavailable") from None\n        finally:\n            os.close(fd)\n\n    def read(self, path, limit=MAX_FILE, private=False):\n        self.budget()\n        parsed = PurePosixPath(path)\n        parent = self.directory(str(parsed.parent))\n        fd = None\n        try:\n            fd = os.open(parsed.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)\n            before = os.fstat(fd)\n            self.safe(before, private=private, path=path)\n            if before.st_size > limit:\n                raise self.error("input_file_limit_exceeded", path, info=before)\n            data = bytearray()\n            while True:\n                self.budget()\n                chunk = os.read(fd, min(4096, limit + 1 - len(data)))\n                if not chunk:\n                    break\n                data.extend(chunk)\n                self.text_bytes += len(chunk)\n                if self.text_bytes > MAX_TEXT:\n                    raise ProbeError("input_limit_exceeded")\n                if len(data) > limit:\n                    raise self.error("input_file_limit_exceeded", path, info=before)\n            after = os.fstat(fd)\n            current = os.stat(parsed.name, dir_fd=parent, follow_symlinks=False)\n\n            def signature(value):\n                return (\n                    value.st_dev,\n                    value.st_ino,\n                    value.st_size,\n                    value.st_mtime_ns,\n                    value.st_ctime_ns,\n                )\n\n            if signature(before) != signature(after) or signature(after) != signature(current):\n                raise ProbeError("input_changed_during_read")\n            try:\n                return bytes(data).decode("utf-8", errors="strict")\n            except UnicodeError:\n                raise ProbeError("metadata_encoding_invalid") from None\n        except FileNotFoundError:\n            raise\n        except OSError:\n            raise self.error("local_metadata_unavailable", path, "unavailable") from None\n        finally:\n            if fd is not None:\n                os.close(fd)\n            os.close(parent)\n\n    def listing(self, path):\n        fd = self.directory(path)\n        rows = []\n        try:\n            with os.scandir(fd) as entries:\n                for entry in entries:\n                    self.budget()\n                    self.entries += 1\n                    if len(rows) >= MAX_DIRECTORY or self.entries > MAX_ENTRIES:\n                        raise ProbeError("metadata_traversal_limit")\n                    rows.append((entry.name, entry.stat(follow_symlinks=False)))\n            return sorted(rows, key=lambda row: row[0])\n        except FileNotFoundError:\n            raise\n        except OSError:\n            raise self.error("local_metadata_unavailable", path, "unavailable") from None\n        finally:\n            os.close(fd)\n\n\ndef _configuration_path(value):\n    if value in CONFIGS:\n        return True\n    path = PurePosixPath(value)\n    if (\n        path.name != "rclone.conf"\n        or ".." in path.parts\n        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None\n    ):\n        return False\n    for root in ROOTS[:2]:\n        if path.is_relative_to(root):\n            parents = path.relative_to(root).parts[:-1]\n            return len(parents) <= 2 and all(\n                part in {"config", "rclone", ".config", "supabase"} for part in parents\n            )\n    return False\n\n\ndef _backup_path(value):\n    path = PurePosixPath(value)\n    if (\n        path.name != "backups"\n        or ".." in path.parts\n        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None\n    ):\n        return False\n    for root in ROOTS:\n        if path.is_relative_to(root):\n            parents = path.relative_to(root).parts[:-1]\n            if root == "/home/ubuntu" and parents and CHILD.fullmatch(parents[0]) is None:\n                return False\n            return len(parents) <= 2 and all(\n                part in DIRECTORIES or CHILD.fullmatch(part) for part in parents\n            )\n    return False\n\n\ndef declarations(text):\n    result = {"routes": [], "config_paths": [], "backup_roots": [], "unresolved": False}\n    seen = set()\n    for line in text.splitlines():\n        key_match = re.match(r"\\s*(?:export\\s+)?([A-Z_]+)=", line)\n        if key_match and key_match[1] in KEYS and len(line) > 300:\n            result["unresolved"] = True\n            continue\n        match = re.fullmatch(r"\\s*(?:export\\s+)?([A-Z_]+)=(.{0,256})\\s*", line)\n        if key_match and key_match[1] in KEYS and match is None:\n            result["unresolved"] = True\n        if not match or match[1] not in KEYS:\n            continue\n        key, value = match[1], match[2].strip()\n        if key in seen:\n            result["unresolved"] = True\n            continue\n        seen.add(key)\n        if value[:1] in {"\'", \'"\'} and value[-1:] == value[:1]:\n            value = value[1:-1]\n        default = re.fullmatch(r"\\$\\{([A-Z_]+):-([^{}]*)\\}", value)\n        origin = "literal_declaration"\n        if default:\n            if default[1] not in DEFAULT_KEYS:\n                result["unresolved"] = True\n                continue\n            value, origin = default[2], "default_not_effective_environment"\n        kind = KEYS[key]\n        if kind == "route":\n            route = re.fullmatch(\n                r"([A-Za-z][A-Za-z0-9_-]{0,31}):(CostFlowBackups|costflow-backups)(?:/(hourly|daily))?",\n                value,\n            )\n            if route:\n                item = {\n                    "alias": route[1],\n                    "prefix": route[2] + ("/" + route[3] if route[3] else ""),\n                    "origin": origin,\n                }\n                if item not in result["routes"]:\n                    result["routes"].append(item)\n            else:\n                result["unresolved"] = True\n        elif kind == "config" and _configuration_path(value):\n            if value not in result["config_paths"]:\n                result["config_paths"].append(value)\n        elif kind == "backup" and _backup_path(value):\n            if value not in result["backup_roots"]:\n                result["backup_roots"].append(value)\n        else:\n            result["unresolved"] = True\n    return result\n\n\ndef remote_types(text, aliases):\n    """Only section alias + backend type. Discard every other key/value line."""\n    selected = {}\n    section = None\n    seen_sections = set()\n    for line in text.splitlines():\n        header = re.fullmatch(r"\\s*\\[([^\\]\\r\\n]{1,64})\\]\\s*", line)\n        if header:\n            section = header[1] if header[1] in aliases else None\n            if section is not None:\n                if section in seen_sections:\n                    raise ProbeError("duplicate_selected_remote")\n                seen_sections.add(section)\n                selected[section] = "unknown"\n            continue\n        if section is None:\n            continue\n        value = re.fullmatch(r"\\s*type\\s*=\\s*([a-z]{1,20})\\s*", line)\n        if value:\n            if selected[section] != "unknown":\n                raise ProbeError("duplicate_remote_type")\n            selected[section] = (\n                value[1] if value[1] in {"onedrive", "crypt", "alias", "local"} else "unsupported"\n            )\n        elif re.match(r"\\s*type\\s*=", line):\n            raise ProbeError("remote_type_invalid")\n    return [{"alias": name, "type": selected[name]} for name in sorted(selected)]\n\n\ndef _cron_spool_metadata(view):\n    """Validate only the observed spool shape; never open cron leaf contents.\n\n    No writable-parent exception is added to LocalView. Only this fixed\n    metadata-only branch may inspect root:112/1730 and its two known leaves.\n    A drift is visible but cannot suppress useful static backup metadata.\n    """\n    result = {\n        "policy": "fixed_stat_only_no_cron_spool_content",\n        "coverage": "unknown",\n        "flags": ["not_atomic_snapshot"],\n        "status": "unqualified",\n        "content_read": False,\n        "job_routing_verified": False,\n        "files": [],\n    }\n    root_view = LocalView(\n        root=view.root, owners=(CRON_ROOT_UID,), seconds=max(0, view.deadline - time.monotonic())\n    )\n    root_view.stage = "cron_spool_stat_only"\n    parent_fd = spool_fd = None\n    before = None\n\n    def signature(info):\n        return (\n            info.st_dev,\n            info.st_ino,\n            info.st_uid,\n            info.st_gid,\n            info.st_mode,\n            info.st_mtime_ns,\n            info.st_ctime_ns,\n        )\n\n    try:\n        parent_fd = root_view.directory("/var/spool/cron")\n        root_view.budget()\n        spool_fd = os.open(\n            "crontabs",\n            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK,\n            dir_fd=parent_fd,\n        )\n        before = os.fstat(spool_fd)\n        if (\n            not stat.S_ISDIR(before.st_mode)\n            or before.st_uid != CRON_ROOT_UID\n            or before.st_gid != CRON_GID\n            or stat.S_IMODE(before.st_mode) != 0o1730\n        ):\n            raise ProbeError(\n                "unsafe_ownership_or_mode",\n                stage="cron_spool_stat_only",\n                category="cron_spool_parent",\n                reason="cron_parent_identity_drift",\n                info=before,\n                owners=(CRON_ROOT_UID,),\n            )\n        result["parent"] = {\n            "uid": before.st_uid,\n            "gid": before.st_gid,\n            "mode": format(stat.S_IMODE(before.st_mode), "04o"),\n        }\n        for name, uid in (("root", CRON_ROOT_UID), ("ubuntu", HOME_UID)):\n            root_view.budget()\n            try:\n                info = os.stat(name, dir_fd=spool_fd, follow_symlinks=False)\n            except FileNotFoundError:\n                result["files"].append({"user": name, "status": "absent", "content_read": False})\n                continue\n            if (\n                not stat.S_ISREG(info.st_mode)\n                or info.st_nlink != 1\n                or info.st_uid != uid\n                or info.st_gid != CRON_GID\n                or stat.S_IMODE(info.st_mode) != 0o600\n            ):\n                raise ProbeError(\n                    "unsafe_ownership_or_mode",\n                    stage="cron_spool_stat_only",\n                    category="cron_spool_" + name,\n                    reason="cron_leaf_identity_drift",\n                    info=info,\n                    owners=(uid,),\n                )\n            result["files"].append(\n                {\n                    "user": name,\n                    "status": "metadata_only",\n                    "uid": info.st_uid,\n                    "gid": info.st_gid,\n                    "mode": "0600",\n                    "content_read": False,\n                }\n            )\n        current = os.stat("crontabs", dir_fd=parent_fd, follow_symlinks=False)\n        if signature(before) != signature(os.fstat(spool_fd)) or signature(before) != signature(\n            current\n        ):\n            raise root_view.error("input_changed_during_read", CRON_SPOOL)\n        result["status"] = "metadata_only"\n    except FileNotFoundError:\n        result["status"] = "absent"\n    except ProbeError as error:\n        if str(error) == "deadline_exceeded":\n            raise\n        result.update(error=str(error), diagnostic=error.diagnostic)\n    except OSError:\n        result.update(\n            error="local_metadata_unavailable",\n            diagnostic={\n                "stage": "cron_spool_stat_only",\n                "path_category": "cron_spool_parent",\n                "reason": "unavailable",\n                "issue_id": "cron_spool_stat_only.cron_spool_parent.unavailable",\n            },\n        )\n    finally:\n        for fd in (spool_fd, parent_fd):\n            if fd is not None:\n                os.close(fd)\n    return result\n\n\ndef _timestamp(seconds):\n    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 -- Ubuntu Python 3.10\n\n\ndef _fatal_optional(error):\n    # Resource and deadline limits are still mandatory, never soft failures.\n    if str(error) in {\n        "deadline_exceeded",\n        "input_limit_exceeded",\n        "metadata_traversal_limit",\n        "output_limit_exceeded",\n    }:\n        raise error\n\n\ndef _optional_error(error, view, path):\n    if isinstance(error, ProbeError):\n        _fatal_optional(error)\n        if error.diagnostic["stage"] == "unspecified":\n            error = view.error(str(error), path)\n        return {\n            "status": "observation_limit"\n            if str(error) == "directory_observation_limit"\n            else "unsafe_unread"\n            if str(error)\n            in {"unsafe_ownership_or_mode", "ordinary_path_required", "single_link_required"}\n            else "unavailable",\n            "error": str(error),\n            "diagnostic": error.diagnostic,\n        }\n    if isinstance(error, FileNotFoundError):\n        return {"status": "absent"}\n    error = view.error("local_metadata_unavailable", path, "unavailable")\n    return {"status": "unavailable", "error": str(error), "diagnostic": error.diagnostic}\n\n\ndef _content_metadata(view, path, private=False):\n    record = {"path": path, "status": "unavailable", "content_read": False, "coverage": "unknown"}\n    prior_bytes = view.text_bytes\n    try:\n        info = view.info(path, private=private)\n        content = view.read(path, MAX_CONFIG if private else MAX_FILE, private=private)\n        if _stat_signature(info) != _stat_signature(view.info(path, private=private)):\n            raise view.error("input_changed_during_read", path)\n        record.update(\n            status="observed_content_metadata",\n            content_read=True,\n            uid=info.st_uid,\n            gid=info.st_gid,\n            mode=format(stat.S_IMODE(info.st_mode), "04o"),\n        )\n        return record, content\n    except (ProbeError, OSError) as error:\n        record.update(\n            _optional_error(error, view, path), content_read=view.text_bytes > prior_bytes\n        )\n        return record, None\n\n\ndef _stat_signature(info):\n    return (\n        info.st_dev,\n        info.st_ino,\n        info.st_uid,\n        info.st_gid,\n        info.st_mode,\n        info.st_nlink,\n        info.st_size,\n        info.st_mtime_ns,\n        info.st_ctime_ns,\n    )\n\n\ndef _stat_metadata(view, fd, name, path):\n    # The directory has passed the ordinary strict ancestor policy. These two\n    # no-follow leaf stats authorize neither opening content nor trusting it.\n    record = {\n        "status": "unavailable",\n        "content_read": False,\n        "coverage": "unknown",\n        "flags": ["untrusted_stat_only", "not_atomic_snapshot"],\n        "stat_pair_match": None,\n    }\n    try:\n        view.budget()\n        before = os.stat(name, dir_fd=fd, follow_symlinks=False)\n        kind = (\n            "file"\n            if stat.S_ISREG(before.st_mode)\n            else "symlink"\n            if stat.S_ISLNK(before.st_mode)\n            else "other"\n        )\n        record.update(\n            status="observed_stat_only",\n            uid=before.st_uid,\n            gid=before.st_gid,\n            mode=format(stat.S_IMODE(before.st_mode), "04o"),\n            links=before.st_nlink,\n            type=kind,\n            bytes=before.st_size,\n        )\n        try:\n            record["mtime_utc"] = _timestamp(before.st_mtime)\n        except (ValueError, OverflowError, OSError):\n            record["mtime_utc"] = None\n            record["flags"].append("timestamp_unavailable")\n        if before.st_uid not in view.owners:\n            record["flags"].append("owner_not_allowed_for_content")\n        if before.st_mode & 0o022:\n            record["flags"].append("group_or_other_writable")\n        if kind != "file":\n            record["flags"].append("not_regular_file")\n        if before.st_nlink != 1:\n            record["flags"].append("multiple_links")\n        view.budget()\n        after = os.stat(name, dir_fd=fd, follow_symlinks=False)\n        record["stat_pair_match"] = _stat_signature(before) == _stat_signature(after)\n        if not record["stat_pair_match"]:\n            record["flags"].append("changed_during_observation")\n        return record, before\n    except FileNotFoundError:\n        record["status"] = "disappeared" if "uid" in record else "absent"\n        if "uid" in record:\n            record["flags"].append("changed_during_observation")\n    except ProbeError as error:\n        _fatal_optional(error)\n        record.update(error=str(error), diagnostic=error.diagnostic)\n    except OSError:\n        error = view.error("local_metadata_unavailable", path, "unavailable")\n        record.update(status="unavailable", error=str(error), diagnostic=error.diagnostic)\n        if "uid" in record:\n            record["flags"].append("stat_comparison_unavailable")\n    return record, None\n\n\ndef _backups(view, paths):\n    view.stage = "backup_metadata"\n    result = []\n    for path in sorted(paths):\n        record = {\n            "directory": path,\n            "status": "unavailable",\n            "coverage": "unknown",\n            "scan_complete": False,\n            "directory_pair_match": None,\n            "entries_scanned": 0,\n            "matching_name_count": 0,\n            "observed_regular_count": 0,\n            "observed_regular_bytes": 0,\n            "issue_counts": {},\n            "latest": [],\n            "omitted_detail_rows": 0,\n        }\n        fd = None\n        try:\n            fd = view.directory(path)\n            before = os.fstat(fd)\n            candidates = []\n            with os.scandir(fd) as entries:\n                for entry in entries:\n                    view.budget()\n                    if record["entries_scanned"] >= MAX_DIRECTORY:\n                        raise view.error("directory_observation_limit", path)\n                    record["entries_scanned"] += 1\n                    view.entries += 1\n                    if view.entries > MAX_ENTRIES:\n                        raise ProbeError("metadata_traversal_limit")\n                    if not ARTIFACT.fullmatch(entry.name):\n                        continue\n                    record["matching_name_count"] += 1\n                    observed, info = _stat_metadata(view, fd, entry.name, path + "/" + entry.name)\n                    for issue in observed["flags"]:\n                        if issue not in {"untrusted_stat_only", "not_atomic_snapshot"}:\n                            record["issue_counts"][issue] = record["issue_counts"].get(issue, 0) + 1\n                    if observed["status"] != "observed_stat_only":\n                        issue = "stat_" + observed["status"]\n                        record["issue_counts"][issue] = record["issue_counts"].get(issue, 0) + 1\n                    if info is not None and stat.S_ISREG(info.st_mode):\n                        record["observed_regular_count"] += 1\n                        record["observed_regular_bytes"] += info.st_size\n                    observed.update(key=entry.name, hash_verified=False, completion_verified=False)\n                    candidates.append(\n                        (info.st_mtime_ns if info is not None else -1, entry.name, observed)\n                    )\n            for _mtime, name, observed in sorted(candidates, reverse=True)[:2]:\n                sidecar, _info = _stat_metadata(\n                    view, fd, name + ".sha256", path + "/" + name + ".sha256"\n                )\n                for issue in sidecar["flags"] + (\n                    [sidecar["status"]] if sidecar["status"] != "observed_stat_only" else []\n                ):\n                    if issue not in {"untrusted_stat_only", "not_atomic_snapshot"}:\n                        key = "checksum_" + issue\n                        record["issue_counts"][key] = record["issue_counts"].get(key, 0) + 1\n                # Sidecar content is also unread in V3; its hash assertion is\n                # unknown, regardless of mode, existence or numeric identity.\n                observed["checksum_metadata"] = sidecar\n                observed["recorded_sha256_assertion"] = None\n                record["latest"].append(observed)\n            current = view.directory(path)\n            try:\n                record["directory_pair_match"] = (\n                    _stat_signature(before)\n                    == _stat_signature(os.fstat(fd))\n                    == _stat_signature(os.fstat(current))\n                )\n            finally:\n                os.close(current)\n            record.update(status="observed_stat_only", scan_complete=True)\n            if not record["directory_pair_match"]:\n                record["issue_counts"]["directory_changed_during_observation"] = 1\n        except (ProbeError, OSError) as error:\n            record.update(_optional_error(error, view, path))\n        finally:\n            if fd is not None:\n                os.close(fd)\n        result.append(record)\n    return result\n\n\ndef collect(view):\n    scripts = []\n    for path in KNOWN_SCRIPTS:\n        view.stage = "script_read"\n        record, content = _content_metadata(view, path)\n        record.update(sha256=None, declarations=None)\n        if content is not None:\n            try:\n                record.update(\n                    sha256=hashlib.sha256(content.encode()).hexdigest(),\n                    declarations=declarations(content),\n                )\n            except ProbeError as error:\n                record.update(_optional_error(error, view, path))\n        scripts.append(record)\n    aliases = {\n        route["alias"]\n        for item in scripts\n        if item["declarations"] is not None\n        for route in item["declarations"]["routes"]\n    }\n    configs = []\n    for path in CONFIGS:\n        view.stage = "rclone_config"\n        record, content = _content_metadata(view, path, private=True)\n        record.update(\n            selected_remote_types=[], encrypted_configuration=None, credential_values_returned=False\n        )\n        if content is not None:\n            try:\n                encrypted = content.startswith("RCLONE_ENCRYPT_V0:")\n                record.update(\n                    selected_remote_types=[] if encrypted else remote_types(content, aliases),\n                    encrypted_configuration=encrypted,\n                )\n            except ProbeError as error:\n                record.update(_optional_error(error, view, path))\n        configs.append(record)\n    spool = _cron_spool_metadata(view)\n    backups = _backups(view, BACKUPS)\n    return {\n        "schema": SCHEMA,\n        "instance_id": INSTANCE,\n        "probe_sha256": getattr(view, "source_sha256", None),\n        "status": "partial_observation",\n        "coverage": "unknown",\n        "output_detail_truncated": False,\n        "observed_at": _timestamp(time.time()),\n        "scripts": scripts,\n        "configs": configs,\n        "matching_system_cron": [],\n        "cron_spool_metadata": spool,\n        "metadata_completeness": "bounded_optional_observations_only",\n        "backups": backups,\n        "prior_owner_completion_metadata": None,\n        "scope": {\n            "local_only": True,\n            "instance_identity_observed": False,\n            "runtime_preflight_verified": getattr(view, "source_sha256", None) is not None,\n            "subprocesses_started": 0,\n            "dump_contents_read": False,\n            "checksum_sidecar_contents_read": False,\n            "credential_values_returned": False,\n            "process_environment_values_read": False,\n            "nonsecret_route_declarations_only": True,\n            "fixed_observed_paths_only": True,\n            "declared_extra_paths_read": False,\n            "cron_spool_contents_read": False,\n            "system_cron_contents_read": False,\n            "owner_completion_contents_read": False,\n            "cron_job_routing_complete": False,\n            "remote_access_performed": False,\n            "writes_performed": False,\n            "effective_runtime_route_verified": False,\n            "production_restore_accepted": False,\n            "transfer_performed": False,\n        },\n        "budget": {"entries_scanned": view.entries, "text_bytes_read": view.text_bytes},\n    }\n\n\ndef _render_observation(record):\n    # Retain every section, status and aggregate warning under the original\n    # stdout cap. Only artifact-detail rows may be omitted, visibly counted.\n    while True:\n        rendered = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\\n"\n        if len(rendered.encode()) <= MAX_OUTPUT:\n            return rendered\n        choices = [item for item in record["backups"] if item["latest"]]\n        if not choices:\n            raise ProbeError("output_limit_exceeded")\n        item = max(choices, key=lambda row: len(row["latest"]))\n        item["latest"].pop()\n        item["omitted_detail_rows"] += 1\n        record["output_detail_truncated"] = True\n\n\ndef _resource_limits():\n    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))\n    resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))\n    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))\n    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))\n\n\ndef _preflight():\n    error = _startup_error()\n    if error:\n        raise ProbeError(error)\n    if os.getuid() != 0 or os.geteuid() != 0:\n        raise ProbeError("owner_root_execution_required")\n    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):\n        raise ProbeError("unsafe_startup_environment")\n    os.environ.clear()\n    os.chdir("/")\n    entry = LocalView()\n    # Runtime and imports use the same isolated Ubuntu contract as host inventory.\n    if not set(sys.path) <= {\n        "/usr/lib/python310.zip",\n        "/usr/lib/python3.10",\n        "/usr/lib/python3.10/lib-dynload",\n    }:\n        raise ProbeError("untrusted_python_path")\n    for module in tuple(sys.modules.values()):\n        origin = getattr(module, "__file__", None)\n        if origin and module is not sys.modules.get("__main__"):\n            if not PurePosixPath(origin).is_relative_to("/usr/lib/python3.10"):\n                raise ProbeError("untrusted_python_module")\n            entry.info(origin)\n    source = entry.read(__file__)\n    if hashlib.sha256(source.encode()).hexdigest() != _entry_digest():\n        raise ProbeError("temporary_source_hash_mismatch")\n    entry.info("/usr/bin/python3.10")\n    release = entry.read("/usr/lib/os-release", 4096)\n    if not re.search(r"^ID=ubuntu$", release, re.M) or not re.search(\n        r\'^VERSION_ID="22\\.04"$\', release, re.M\n    ):\n        raise ProbeError("ubuntu_2204_required")\n    with open("/proc/1/comm", encoding="ascii") as handle:\n        if handle.read(256).strip() != "systemd":\n            raise ProbeError("host_namespace_required")\n    if os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino:\n        raise ProbeError("host_namespace_required")\n    _resource_limits()\n    entry.stage = "home_identity"\n    owners = {0}\n    try:\n        parent = entry.directory("/home")\n        try:\n            home = os.stat("ubuntu", dir_fd=parent, follow_symlinks=False)\n            if not stat.S_ISDIR(home.st_mode) or home.st_mode & 0o022 or home.st_uid != HOME_UID:\n                raise ProbeError(\n                    "unsafe_ownership_or_mode",\n                    stage="home_identity",\n                    category="ubuntu_home",\n                    reason="home_uid_drift"\n                    if home.st_uid != HOME_UID\n                    else "home_directory_invalid",\n                    info=home,\n                    owners=(HOME_UID,),\n                )\n            owners.add(home.st_uid)\n        finally:\n            os.close(parent)\n    except FileNotFoundError:\n        raise ProbeError(\n            "local_metadata_unavailable",\n            stage="home_identity",\n            category="ubuntu_home",\n            reason="unavailable",\n        ) from None\n    view = LocalView(owners=owners)\n    view.source_sha256 = _entry_digest()\n    return view\n\n\ndef main():\n    def deadline(_signum, _frame):\n        raise ProbeError("deadline_exceeded")\n\n    try:\n        signal.signal(signal.SIGALRM, deadline)\n        signal.setitimer(signal.ITIMER_REAL, 37)\n        record = collect(_preflight())\n        rendered = _render_observation(record)\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        sys.stdout.write(rendered)\n        return 0\n    except ProbeError as error:\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        _blocked(str(error), error.diagnostic)\n        return 1\n    except Exception:\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        _blocked("local_metadata_unavailable", ProbeError("local_metadata_unavailable").diagnostic)\n        return 1\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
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

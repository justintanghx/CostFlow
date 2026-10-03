"""Owner-console packaging of the unchanged local metadata probe.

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

SCHEMA = "costflow.local_backup_metadata_delivery.v1"
PROBE_SHA256 = "c3b1b483334fbad2d8e0c07050240f1b444c3483d5b8ca34f254d66b6f9e61d9"
PROBE_SIZE = 30254
# Offline packaging replaces this literal, preserving every original source byte.
PROBE_SOURCE = b'"""Temporary, no-argument LOCAL backup metadata probe for Ubuntu Python 3.10.\n\nPreparation only: repository entry refuses execution. An owner-approved copy\nmust live at /run/costflow-backup-metadata-<its SHA256>/probe.py, root-owned.\nNo subprocess, network, rclone execution, dump reads, writes or permission changes.\n"""\n\nimport sys\n\nSCHEMA = "costflow.local_backup_metadata.v1"\nINSTANCE = "lhins-aj1j9uqu"\nENTRY_PREFIX = "/run/costflow-backup-metadata-"\n\n\ndef _entry_digest():\n    entry = __file__\n    if not entry.startswith(ENTRY_PREFIX) or not entry.endswith("/probe.py"):\n        return None\n    digest = entry[len(ENTRY_PREFIX) : -len("/probe.py")]\n    return digest if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) else None\n\n\ndef _startup_error():\n    if _entry_digest() is None or sys.argv != [__file__]:\n        return "temporary_fixed_entry_required"\n    if sys.platform != "linux" or sys.executable != "/usr/bin/python3.10":\n        return "ubuntu_python310_required"\n    if sys.version_info[:2] != (3, 10):\n        return "ubuntu_python310_required"\n    if not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):\n        return "isolated_interpreter_required"\n    return None\n\n\ndef _blocked(code):\n    sys.stdout.write(\'{"schema":"\' + SCHEMA + \'","status":"blocked","error":"\' + code + \'"}\\n\')\n\n\nif __name__ == "__main__":\n    _error = _startup_error()\n    if _error:\n        _blocked(_error)\n        raise SystemExit(1)\n\nimport os  # noqa: E402\n\nif __name__ == "__main__":\n    if os.getuid() != 0 or os.geteuid() != 0:\n        _blocked("owner_root_execution_required")\n        raise SystemExit(1)\n    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):\n        _blocked("unsafe_startup_environment")\n        raise SystemExit(1)\n    os.environ.clear()\n    os.chdir("/")\n\nimport hashlib  # noqa: E402\nimport json  # noqa: E402\nimport re  # noqa: E402\nimport resource  # noqa: E402\nimport signal  # noqa: E402\nimport stat  # noqa: E402\nimport time  # noqa: E402\nfrom datetime import datetime, timezone  # noqa: E402\nfrom pathlib import PurePosixPath  # noqa: E402\n\nSCRIPT_NAMES = frozenset({"backup.sh", "cf-backup.sh", "onedrive-upload.sh"})\nROOTS = ("/opt/costflow", "/opt/supabase", "/home/ubuntu")\nCHILD = re.compile(r"(?:costflow|supabase)(?:-[A-Za-z0-9_-]{1,70})?\\Z")\nDIRECTORIES = frozenset({"scripts", "admin_service", "config", "supabase"})\nCONFIGS = (\n    "/home/ubuntu/.config/rclone/rclone.conf",\n    "/root/.config/rclone/rclone.conf",\n)\nBACKUPS = (\n    "/opt/costflow/backups/hourly",\n    "/opt/costflow/backups/daily",\n    "/home/ubuntu/backups",\n    "/opt/supabase/backups/hourly",\n    "/opt/supabase/backups/daily",\n)\nCRON_FILES = (\n    "/etc/cron.d/costflow-backup",\n    "/etc/cron.d/costflow-onedrive",\n    "/var/spool/cron/crontabs/root",\n    "/var/spool/cron/crontabs/ubuntu",\n)\nMETADATA = "/etc/costflow-host-inventory/recovery-metadata.json"\nKEYS = {\n    "REMOTE": "route",\n    "RCLONE_REMOTE": "route",\n    "COSTFLOW_ONEDRIVE_REMOTE": "route",\n    "COSTFLOW_RCLONE_REMOTE": "route",\n    "CFG": "config",\n    "RCLONE_CONFIG_FILE": "config",\n    "RCLONE_CONFIG": "config",\n    "COSTFLOW_RCLONE_CONFIG": "config",\n    "BACKUP_DIR": "backup",\n    "COSTFLOW_BACKUP_DIR": "backup",\n}\nDEFAULT_KEYS = frozenset(\n    {\n        "COSTFLOW_ONEDRIVE_REMOTE",\n        "COSTFLOW_RCLONE_REMOTE",\n        "COSTFLOW_RCLONE_CONFIG",\n        "RCLONE_CONFIG",\n        "COSTFLOW_BACKUP_DIR",\n    }\n)\nHEX = re.compile(r"[0-9a-f]{64}\\Z")\nUTC_TIME = re.compile(r"\\d{4}-\\d\\d-\\d\\dT\\d\\d:\\d\\d:\\d\\dZ\\Z")\nARTIFACT = re.compile(\n    r"costflow-\\d{8}(?:-[A-Za-z0-9-]{1,70})?\\.(?:dump(?:\\.(?:zst|gz))?|sql(?:\\.(?:zst|gz))?)\\Z"\n)\nMAX_FILE = 131072\nMAX_CONFIG = 65536\nMAX_TEXT = 1048576\nMAX_DIRECTORY = 512\nMAX_ENTRIES = 2048\nMAX_SCRIPTS = 8\nMAX_OUTPUT = 8192\n\n\nclass ProbeError(Exception):\n    """Fixed codes only; never serialize exception details or input bytes."""\n\n    def __init__(self, code):\n        allowed = {\n            "deadline_exceeded",\n            "unsafe_ownership_or_mode",\n            "ordinary_path_required",\n            "single_link_required",\n            "fixed_scope_path_required",\n            "input_limit_exceeded",\n            "input_changed_during_read",\n            "metadata_encoding_invalid",\n            "metadata_traversal_limit",\n            "duplicate_selected_remote",\n            "duplicate_remote_type",\n            "remote_type_invalid",\n            "script_count_limit",\n            "cron_count_limit",\n            "job_count_limit",\n            "completion_metadata_invalid",\n            "declared_path_count_limit",\n            "untrusted_python_path",\n            "untrusted_python_module",\n            "temporary_source_hash_mismatch",\n            "ubuntu_2204_required",\n            "host_namespace_required",\n            "output_limit_exceeded",\n            "local_metadata_unavailable",\n            "temporary_fixed_entry_required",\n            "ubuntu_python310_required",\n            "isolated_interpreter_required",\n            "owner_root_execution_required",\n            "unsafe_startup_environment",\n        }\n        super().__init__(code if code in allowed else "local_metadata_unavailable")\n\n\nclass LocalView:\n    """Descriptor-relative, no-symlink reads. Alternate root is test API only."""\n\n    def __init__(self, root="/", owners=(0,), seconds=35):\n        self.root = root\n        self.owners = frozenset(owners)\n        self.deadline = time.monotonic() + seconds\n        self.text_bytes = 0\n        self.entries = 0\n\n    def budget(self):\n        if time.monotonic() > self.deadline:\n            raise ProbeError("deadline_exceeded")\n\n    def safe(self, info, directory=False, private=False):\n        if info.st_uid not in self.owners or info.st_mode & (0o077 if private else 0o022):\n            raise ProbeError("unsafe_ownership_or_mode")\n        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):\n            raise ProbeError("ordinary_path_required")\n        if not directory and info.st_nlink != 1:\n            raise ProbeError("single_link_required")\n\n    def directory(self, path):\n        self.budget()\n        parsed = PurePosixPath(path)\n        if not parsed.is_absolute() or ".." in parsed.parts:\n            raise ProbeError("fixed_scope_path_required")\n        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK\n        fd = os.open(self.root, flags)\n        try:\n            self.safe(os.fstat(fd), directory=True)\n            for part in parsed.parts[1:]:\n                self.budget()\n                child = os.open(part, flags, dir_fd=fd)\n                os.close(fd)\n                fd = child\n                self.safe(os.fstat(fd), directory=True)\n            return fd\n        except BaseException:\n            os.close(fd)\n            raise\n\n    def info(self, path, private=False):\n        parent, name = str(PurePosixPath(path).parent), PurePosixPath(path).name\n        fd = self.directory(parent)\n        try:\n            info = os.stat(name, dir_fd=fd, follow_symlinks=False)\n            self.safe(info, private=private)\n            return info\n        finally:\n            os.close(fd)\n\n    def read(self, path, limit=MAX_FILE, private=False):\n        self.budget()\n        parsed = PurePosixPath(path)\n        parent = self.directory(str(parsed.parent))\n        fd = None\n        try:\n            fd = os.open(parsed.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)\n            before = os.fstat(fd)\n            self.safe(before, private=private)\n            if before.st_size > limit:\n                raise ProbeError("input_limit_exceeded")\n            data = bytearray()\n            while True:\n                self.budget()\n                chunk = os.read(fd, min(4096, limit + 1 - len(data)))\n                if not chunk:\n                    break\n                data.extend(chunk)\n                self.text_bytes += len(chunk)\n                if len(data) > limit or self.text_bytes > MAX_TEXT:\n                    raise ProbeError("input_limit_exceeded")\n            after = os.fstat(fd)\n            current = os.stat(parsed.name, dir_fd=parent, follow_symlinks=False)\n\n            def signature(value):\n                return (\n                    value.st_dev,\n                    value.st_ino,\n                    value.st_size,\n                    value.st_mtime_ns,\n                    value.st_ctime_ns,\n                )\n\n            if signature(before) != signature(after) or signature(after) != signature(current):\n                raise ProbeError("input_changed_during_read")\n            try:\n                return bytes(data).decode("utf-8", errors="strict")\n            except UnicodeError:\n                raise ProbeError("metadata_encoding_invalid") from None\n        finally:\n            if fd is not None:\n                os.close(fd)\n            os.close(parent)\n\n    def listing(self, path):\n        fd = self.directory(path)\n        rows = []\n        try:\n            with os.scandir(fd) as entries:\n                for entry in entries:\n                    self.budget()\n                    self.entries += 1\n                    if len(rows) >= MAX_DIRECTORY or self.entries > MAX_ENTRIES:\n                        raise ProbeError("metadata_traversal_limit")\n                    rows.append((entry.name, entry.stat(follow_symlinks=False)))\n            return sorted(rows, key=lambda row: row[0])\n        finally:\n            os.close(fd)\n\n\ndef _configuration_path(value):\n    if value in CONFIGS:\n        return True\n    path = PurePosixPath(value)\n    if (\n        path.name != "rclone.conf"\n        or ".." in path.parts\n        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None\n    ):\n        return False\n    for root in ROOTS[:2]:\n        if path.is_relative_to(root):\n            parents = path.relative_to(root).parts[:-1]\n            return len(parents) <= 2 and all(\n                part in {"config", "rclone", ".config", "supabase"} for part in parents\n            )\n    return False\n\n\ndef _backup_path(value):\n    path = PurePosixPath(value)\n    if (\n        path.name != "backups"\n        or ".." in path.parts\n        or re.fullmatch(r"/[A-Za-z0-9_./-]{1,180}", value) is None\n    ):\n        return False\n    for root in ROOTS:\n        if path.is_relative_to(root):\n            parents = path.relative_to(root).parts[:-1]\n            if root == "/home/ubuntu" and parents and CHILD.fullmatch(parents[0]) is None:\n                return False\n            return len(parents) <= 2 and all(\n                part in DIRECTORIES or CHILD.fullmatch(part) for part in parents\n            )\n    return False\n\n\ndef declarations(text):\n    result = {"routes": [], "config_paths": [], "backup_roots": [], "unresolved": False}\n    seen = set()\n    for line in text.splitlines():\n        key_match = re.match(r"\\s*(?:export\\s+)?([A-Z_]+)=", line)\n        if key_match and key_match[1] in KEYS and len(line) > 300:\n            result["unresolved"] = True\n            continue\n        match = re.fullmatch(r"\\s*(?:export\\s+)?([A-Z_]+)=(.{0,256})\\s*", line)\n        if key_match and key_match[1] in KEYS and match is None:\n            result["unresolved"] = True\n        if not match or match[1] not in KEYS:\n            continue\n        key, value = match[1], match[2].strip()\n        if key in seen:\n            result["unresolved"] = True\n            continue\n        seen.add(key)\n        if value[:1] in {"\'", \'"\'} and value[-1:] == value[:1]:\n            value = value[1:-1]\n        default = re.fullmatch(r"\\$\\{([A-Z_]+):-([^{}]*)\\}", value)\n        origin = "literal_declaration"\n        if default:\n            if default[1] not in DEFAULT_KEYS:\n                result["unresolved"] = True\n                continue\n            value, origin = default[2], "default_not_effective_environment"\n        kind = KEYS[key]\n        if kind == "route":\n            route = re.fullmatch(\n                r"([A-Za-z][A-Za-z0-9_-]{0,31}):(CostFlowBackups|costflow-backups)(?:/(hourly|daily))?",\n                value,\n            )\n            if route:\n                item = {\n                    "alias": route[1],\n                    "prefix": route[2] + ("/" + route[3] if route[3] else ""),\n                    "origin": origin,\n                }\n                if item not in result["routes"]:\n                    result["routes"].append(item)\n            else:\n                result["unresolved"] = True\n        elif kind == "config" and _configuration_path(value):\n            if value not in result["config_paths"]:\n                result["config_paths"].append(value)\n        elif kind == "backup" and _backup_path(value):\n            if value not in result["backup_roots"]:\n                result["backup_roots"].append(value)\n        else:\n            result["unresolved"] = True\n    return result\n\n\ndef remote_types(text, aliases):\n    """Only section alias + backend type. Discard every other key/value line."""\n    selected = {}\n    section = None\n    seen_sections = set()\n    for line in text.splitlines():\n        header = re.fullmatch(r"\\s*\\[([^\\]\\r\\n]{1,64})\\]\\s*", line)\n        if header:\n            section = header[1] if header[1] in aliases else None\n            if section is not None:\n                if section in seen_sections:\n                    raise ProbeError("duplicate_selected_remote")\n                seen_sections.add(section)\n                selected[section] = "unknown"\n            continue\n        if section is None:\n            continue\n        value = re.fullmatch(r"\\s*type\\s*=\\s*([a-z]{1,20})\\s*", line)\n        if value:\n            if selected[section] != "unknown":\n                raise ProbeError("duplicate_remote_type")\n            selected[section] = (\n                value[1] if value[1] in {"onedrive", "crypt", "alias", "local"} else "unsupported"\n            )\n        elif re.match(r"\\s*type\\s*=", line):\n            raise ProbeError("remote_type_invalid")\n    return [{"alias": name, "type": selected[name]} for name in sorted(selected)]\n\n\ndef _scripts(view):\n    found = []\n    for root in ROOTS:\n        pending = [(root, 0)]\n        while pending:\n            directory, depth = pending.pop(0)\n            try:\n                rows = view.listing(directory)\n            except FileNotFoundError:\n                continue\n            for name, info in rows:\n                path = str(PurePosixPath(directory) / name)\n                if name in SCRIPT_NAMES:\n                    view.safe(info)\n                    found.append(path)\n                    if len(found) > MAX_SCRIPTS:\n                        raise ProbeError("script_count_limit")\n                elif (\n                    stat.S_ISDIR(info.st_mode)\n                    and depth < 2\n                    and (\n                        (directory == "/home/ubuntu" and CHILD.fullmatch(name))\n                        or (\n                            directory != "/home/ubuntu"\n                            and (name in DIRECTORIES or CHILD.fullmatch(name))\n                        )\n                    )\n                ):\n                    pending.append((path, depth + 1))\n    return sorted(set(found))\n\n\ndef _cron(view, scripts):\n    rows = []\n    paths = set(CRON_FILES)\n    try:\n        for name, info in view.listing("/etc/cron.d"):\n            if re.fullmatch(r"(?:costflow|supabase)[A-Za-z0-9_-]{0,60}", name):\n                view.safe(info)\n                paths.add("/etc/cron.d/" + name)\n    except FileNotFoundError:\n        pass\n    if len(paths) > 12:\n        raise ProbeError("cron_count_limit")\n    for path in sorted(paths):\n        try:\n            text = view.read(path, 32768)\n        except FileNotFoundError:\n            continue\n        settings = declarations(text)\n        for line in text.splitlines():\n            if line.lstrip().startswith("#"):\n                continue\n            for script in scripts:\n                if re.search(r"(?:^|[\\s\\"\'])" + re.escape(script) + r"(?:$|[\\s\\"\'])", line):\n                    inline = []\n                    for assignment in re.finditer(\n                        r"""(?:^|\\s)([A-Z_]+)=("[^"\\r\\n]*"|\'[^\'\\r\\n]*\'|[^\\s]+)""", line\n                    ):\n                        if assignment[1] in KEYS:\n                            inline.append(assignment[1] + "=" + assignment[2])\n                    job_settings = declarations("\\n".join(inline))\n                    declared = {\n                        key: settings[key] + job_settings[key]\n                        for key in ("routes", "config_paths", "backup_roots")\n                    }\n                    declared["unresolved"] = settings["unresolved"] or job_settings["unresolved"]\n                    fields = line.split()\n                    if len(fields) < 6 or any(\n                        re.fullmatch(r"[0-9*/,\\-]{1,24}", field) is None for field in fields[:5]\n                    ):\n                        rows.append(\n                            {\n                                "file": path,\n                                "script": script,\n                                "schedule": "unknown",\n                                "user": "unknown",\n                                "declarations": declared,\n                            }\n                        )\n                        continue\n                    user = (\n                        fields[5] if path.startswith("/etc/cron.d/") else PurePosixPath(path).name\n                    )\n                    rows.append(\n                        {\n                            "file": path,\n                            "script": script,\n                            "schedule": " ".join(fields[:5]),\n                            "user": user if user in {"root", "ubuntu"} else "unknown",\n                            "declarations": declared,\n                        }\n                    )\n                    if len(rows) > 12:\n                        raise ProbeError("job_count_limit")\n        if len(rows) > 12:\n            raise ProbeError("job_count_limit")\n    return rows\n\n\ndef _timestamp(seconds):\n    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017 -- Ubuntu Python 3.10\n\n\ndef _backups(view, paths):\n    result = []\n    for path in sorted(paths):\n        try:\n            rows = view.listing(path)\n        except FileNotFoundError:\n            continue\n        artifacts = []\n        for name, info in rows:\n            if ARTIFACT.fullmatch(name):\n                view.safe(info)\n                artifacts.append((name, info))\n        latest = sorted(artifacts, key=lambda row: (row[1].st_mtime_ns, row[0]), reverse=True)[:2]\n        records = []\n        for name, info in latest:\n            assertion = None\n            receipt_status = "absent"\n            try:\n                raw = view.read(path + "/" + name + ".sha256", 512)\n                match = re.fullmatch(\n                    r"([0-9a-f]{64})(?:[ \\t]+\\*?" + re.escape(name) + r")?\\n?", raw\n                )\n                if match:\n                    assertion = match[1]\n                    receipt_status = "syntax_valid_assertion"\n                else:\n                    receipt_status = "invalid"\n            except FileNotFoundError:\n                pass\n            records.append(\n                {\n                    "key": name,\n                    "bytes": info.st_size,\n                    "mtime_utc": _timestamp(info.st_mtime),\n                    "recorded_sha256_assertion": assertion,\n                    "checksum_receipt_status": receipt_status,\n                    "dump_content_read": False,\n                    "hash_verified": False,\n                    "completed_at": None,\n                    "completion_verified": False,\n                }\n            )\n        result.append(\n            {\n                "directory": path,\n                "entries_scanned": len(rows),\n                "artifact_count": len(artifacts),\n                "artifact_bytes": sum(info.st_size for _, info in artifacts),\n                "scan_complete": True,\n                "latest": records,\n            }\n        )\n    return result\n\n\ndef _completion(view):\n    try:\n        text = view.read(METADATA, 8192, private=True)\n    except FileNotFoundError:\n        return None\n\n    def unique(pairs):\n        value = {}\n        for key, item in pairs:\n            if key in value:\n                raise ProbeError("completion_metadata_invalid")\n            value[key] = item\n        return value\n\n    try:\n        record = json.loads(text, object_pairs_hook=unique)\n        if set(record) != {\n            "schema",\n            "instance_id",\n            "captured_at",\n            "source_fingerprint_sha256",\n            "migration_ledger_sha256",\n            "coverage",\n            "backups",\n        }:\n            raise ValueError\n        if record["schema"] != "costflow.recovery_metadata.v1" or record["instance_id"] != INSTANCE:\n            raise ValueError\n        for key in ("source_fingerprint_sha256", "migration_ledger_sha256"):\n            if not isinstance(record[key], str) or HEX.fullmatch(record[key]) is None:\n                raise ValueError\n        if (\n            not isinstance(record["captured_at"], str)\n            or UTC_TIME.fullmatch(record["captured_at"]) is None\n        ):\n            raise ValueError\n        captured = datetime.strptime(record["captured_at"], "%Y-%m-%dT%H:%M:%SZ")\n        coverage = record["coverage"]\n        if set(coverage) != {\n            "all_databases",\n            "global_roles",\n            "attachments",\n            "configuration",\n            "decryption_material",\n        } or any(\n            value not in {"unknown", "excluded", "owner_asserted_covered"}\n            for value in coverage.values()\n        ):\n            raise ValueError\n        if set(record["backups"]) != {"hourly", "daily_secondary"}:\n            raise ValueError\n        for item in record["backups"].values():\n            if item is None:\n                continue\n            if set(item) != {\n                "completed_at",\n                "artifact_sha256",\n                "bytes",\n                "complete",\n                "readback_verified",\n                "source_fingerprint_sha256",\n            }:\n                raise ValueError\n            if type(item["bytes"]) is not int or not 0 < item["bytes"] <= 2**50:\n                raise ValueError\n            if any(type(item[field]) is not bool for field in ("complete", "readback_verified")):\n                raise ValueError\n            if (\n                not isinstance(item["artifact_sha256"], str)\n                or HEX.fullmatch(item["artifact_sha256"]) is None\n                or item["source_fingerprint_sha256"] != record["source_fingerprint_sha256"]\n            ):\n                raise ValueError\n            if (\n                not isinstance(item["completed_at"], str)\n                or UTC_TIME.fullmatch(item["completed_at"]) is None\n            ):\n                raise ValueError\n            if datetime.strptime(item["completed_at"], "%Y-%m-%dT%H:%M:%SZ") > captured:\n                raise ValueError\n        return {\n            "file": METADATA,\n            "record_sha256": hashlib.sha256(text.encode()).hexdigest(),\n            "captured_at": record["captured_at"],\n            "backups": record["backups"],\n            "assertion_only": True,\n            "local_artifact_binding_verified": False,\n        }\n    except (ValueError, TypeError, KeyError, AttributeError):\n        raise ProbeError("completion_metadata_invalid") from None\n\n\ndef collect(view):\n    scripts = []\n    config_paths = set(CONFIGS)\n    backup_paths = set(BACKUPS)\n    for path in _scripts(view):\n        source = view.read(path)\n        settings = declarations(source)\n        scripts.append(\n            {\n                "path": path,\n                "sha256": hashlib.sha256(source.encode()).hexdigest(),\n                "declarations": settings,\n            }\n        )\n        config_paths.update(settings["config_paths"])\n        for backup in settings["backup_roots"]:\n            if backup == "/home/ubuntu/backups":\n                backup_paths.add(backup)\n            else:\n                backup_paths.update({backup + "/hourly", backup + "/daily"})\n    cron = _cron(view, [item["path"] for item in scripts])\n    for item in cron:\n        config_paths.update(item["declarations"]["config_paths"])\n    if len(config_paths) > 6 or len(backup_paths) > 8:\n        raise ProbeError("declared_path_count_limit")\n    aliases = {route["alias"] for item in scripts for route in item["declarations"]["routes"]}\n    aliases.update(route["alias"] for item in cron for route in item["declarations"]["routes"])\n    configs = []\n    for path in sorted(config_paths):\n        try:\n            info = view.info(path, private=True)\n            content = view.read(path, MAX_CONFIG, private=True)\n            encrypted = content.startswith("RCLONE_ENCRYPT_V0:")\n            types = [] if encrypted else remote_types(content, aliases)\n        except FileNotFoundError:\n            continue\n        configs.append(\n            {\n                "path": path,\n                "owner_uid": info.st_uid,\n                "mode": format(stat.S_IMODE(info.st_mode), "04o"),\n                "selected_remote_types": types,\n                "encrypted_configuration": encrypted,\n                "credential_values_returned": False,\n            }\n        )\n    return {\n        "schema": SCHEMA,\n        "instance_id": INSTANCE,\n        "probe_sha256": getattr(view, "source_sha256", None),\n        "status": "metadata_only",\n        "observed_at": _timestamp(time.time()),\n        "scripts": scripts,\n        "matching_cron": cron,\n        "configs": configs,\n        "backups": _backups(view, backup_paths),\n        "prior_owner_completion_metadata": _completion(view),\n        "scope": {\n            "local_only": True,\n            "instance_identity_observed": False,\n            "runtime_preflight_verified": getattr(view, "source_sha256", None) is not None,\n            "subprocesses_started": 0,\n            "dump_contents_read": False,\n            "credential_values_returned": False,\n            "process_environment_values_read": False,\n            "nonsecret_route_declarations_only": True,\n            "remote_access_performed": False,\n            "writes_performed": False,\n            "effective_runtime_route_verified": False,\n            "production_restore_accepted": False,\n            "transfer_performed": False,\n        },\n        "budget": {"entries_scanned": view.entries, "text_bytes_read": view.text_bytes},\n    }\n\n\ndef _resource_limits():\n    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))\n    resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))\n    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))\n    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))\n\n\ndef _preflight():\n    error = _startup_error()\n    if error:\n        raise ProbeError(error)\n    if os.getuid() != 0 or os.geteuid() != 0:\n        raise ProbeError("owner_root_execution_required")\n    if any(key.startswith(("LD_", "PYTHON")) or key in {"BASH_ENV", "ENV"} for key in os.environ):\n        raise ProbeError("unsafe_startup_environment")\n    os.environ.clear()\n    os.chdir("/")\n    entry = LocalView()\n    # Runtime and imports use the same isolated Ubuntu contract as host inventory.\n    if not set(sys.path) <= {\n        "/usr/lib/python310.zip",\n        "/usr/lib/python3.10",\n        "/usr/lib/python3.10/lib-dynload",\n    }:\n        raise ProbeError("untrusted_python_path")\n    for module in tuple(sys.modules.values()):\n        origin = getattr(module, "__file__", None)\n        if origin and module is not sys.modules.get("__main__"):\n            if not PurePosixPath(origin).is_relative_to("/usr/lib/python3.10"):\n                raise ProbeError("untrusted_python_module")\n            entry.info(origin)\n    source = entry.read(__file__)\n    if hashlib.sha256(source.encode()).hexdigest() != _entry_digest():\n        raise ProbeError("temporary_source_hash_mismatch")\n    entry.info("/usr/bin/python3.10")\n    release = entry.read("/usr/lib/os-release", 4096)\n    if not re.search(r"^ID=ubuntu$", release, re.M) or not re.search(\n        r\'^VERSION_ID="22\\.04"$\', release, re.M\n    ):\n        raise ProbeError("ubuntu_2204_required")\n    with open("/proc/1/comm", encoding="ascii") as handle:\n        if handle.read(256).strip() != "systemd":\n            raise ProbeError("host_namespace_required")\n    if os.stat("/proc/self/ns/net").st_ino != os.stat("/proc/1/ns/net").st_ino:\n        raise ProbeError("host_namespace_required")\n    _resource_limits()\n    owners = {0}\n    try:\n        parent = entry.directory("/home")\n        try:\n            home = os.stat("ubuntu", dir_fd=parent, follow_symlinks=False)\n            if (\n                not stat.S_ISDIR(home.st_mode)\n                or home.st_mode & 0o022\n                or not 0 <= home.st_uid < 65534\n            ):\n                raise ProbeError("unsafe_ownership_or_mode")\n            owners.add(home.st_uid)\n        finally:\n            os.close(parent)\n    except FileNotFoundError:\n        pass\n    view = LocalView(owners=owners)\n    view.source_sha256 = _entry_digest()\n    return view\n\n\ndef main():\n    def deadline(_signum, _frame):\n        raise ProbeError("deadline_exceeded")\n\n    try:\n        signal.signal(signal.SIGALRM, deadline)\n        signal.setitimer(signal.ITIMER_REAL, 37)\n        record = collect(_preflight())\n        rendered = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\\n"\n        if len(rendered.encode()) > MAX_OUTPUT:\n            raise ProbeError("output_limit_exceeded")\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        sys.stdout.write(rendered)\n        return 0\n    except ProbeError as error:\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        _blocked(str(error))\n        return 1\n    except Exception:\n        signal.setitimer(signal.ITIMER_REAL, 0)\n        _blocked("local_metadata_unavailable")\n        return 1\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
UPLOAD_NAME = "costflow-backup-metadata-owner-20261003.py"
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


class DeliveryError(Exception):
    """Fixed internal codes only; raw OS and child errors never cross stdout."""

    probe = None


def fail(code):
    raise DeliveryError(code)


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
    if len(PROBE_SOURCE) != PROBE_SIZE or hashlib.sha256(PROBE_SOURCE).hexdigest() != PROBE_SHA256:
        fail("immutable_probe_mismatch")
    module = {"__name__": "costflow_immutable_probe", "__file__": DIRECTORY + "/probe.py"}
    exec(compile(PROBE_SOURCE, module["__file__"], "exec"), module)
    return module


def binary_hash(view, path):
    parent = view.directory(str(Path(path).parent))
    fd = None
    try:
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        before = os.fstat(fd)
        view.safe(before)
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
    try:
        home = view.directory("/home")
        try:
            info = os.stat("ubuntu", dir_fd=home, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022 or info.st_uid >= 65534:
                fail("ubuntu_home_invalid")
            owners.add(info.st_uid)
        finally:
            os.close(home)
    except FileNotFoundError:
        pass
    if signature[2] not in owners or signature[4] & 0o022 or signature[5] != 1:
        fail("uploaded_file_invalid")
    if not stat.S_ISREG(signature[4]) or signature[6] > MAX_PACKAGE:
        fail("uploaded_file_invalid")
    age = time.time_ns() - signature[8]
    if not -30 * 10**9 <= age <= 600 * 10**9:
        fail("fresh_upload_required")
    return signature, view


class TemporaryFiles:
    """Only the three literal, newly owned files/directories may be retired."""

    def __init__(self, signature, view, root="/"):
        # Alternate root is a synthetic test API, never a CLI/environment option.
        self.signature, self.view, self.root = signature, view, Path(root)
        self.run_fd = self.directory_fd = self.tmp_fd = None
        self.directory_signature = self.probe_signature = None
        self.cleanup = {"probe": "not_created", "directory": "not_created", "upload": "preserved"}

    def stage(self):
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
        # Consume the exact fresh upload before execution. A concurrent stale
        # snapshot cannot run a second probe after this one removes its lock.
        self.tmp_fd = os.open(str(self.root / "tmp"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        tmp = os.fstat(self.tmp_fd)
        if tmp.st_uid not in self.view.owners or not tmp.st_mode & stat.S_ISVTX:
            fail("trusted_sticky_tmp_required")
        current = os.stat(UPLOAD_NAME, dir_fd=self.tmp_fd, follow_symlinks=False)
        if identity(current) != self.signature:
            fail("uploaded_file_changed")
        os.unlink(UPLOAD_NAME, dir_fd=self.tmp_fd)
        self.cleanup["upload"] = "removed_exact_fresh_upload"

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
        record = json.loads(data["out"])
        if (
            not isinstance(record, dict)
            or record.get("schema") != "costflow.local_backup_metadata.v1"
            or record.get("status") not in {"metadata_only", "blocked"}
        ):
            fail("probe_receipt_invalid")
        if status != 0 or record["status"] != "metadata_only":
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
        record.update(status="completed", error=None)
    except DeliveryError as error:
        record["error"] = str(error)
        record["probe"] = error.probe
    except Exception:
        pass
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if temporary is not None:
            if not temporary.retire():
                record.update(status="blocked", error="owned_temporary_cleanup_incomplete")
            record["cleanup"] = temporary.cleanup
    rendered = json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n"
    if len(rendered.encode()) > MAX_RECEIPT:
        rendered = (
            '{"schema":"' + SCHEMA + '","status":"blocked","error":"delivery_output_limit"}\n'
        )
        record["status"] = "blocked"
    sys.stdout.write(rendered)
    return 0 if record["status"] == "completed" else 1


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
        ' print(\'{"status":"blocked","error":"upload_or_sealed_launch_invalid"}\');raise SystemExit(1)\n'
        "CF_LOCAL\n"
    ).encode("ascii")


if __name__ == "__main__":
    raise SystemExit(main())

"""Fixed, read-only local backup/resource check; never starts a restore.

Standalone Python3.10+ stdlib candidate for the owner's fixed TAT command.
Only literal selected files and root resource metadata are read. Backup bytes
are hashed, never emitted or copied. No arguments, credentials, Docker,
subprocess, network, installation or cleanup.
"""

import hashlib
import json
import os
import re
import resource
import shlex
import stat
import sys
from datetime import datetime, timezone

MIN_ROOT_FREE_BYTES = 15 * 1024**3
MAX_ROOT_USAGE_PERCENT = 65
MAX_MEMINFO_BYTES = 8192
MAX_OUTPUT_BYTES = 8192
MEM_KEYS = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")
DAILY = "/opt/costflow/backups/daily/costflow-20261003.dump.zst"
SCRIPTS = {"backup": "/opt/costflow/backup.sh", "upload": "/opt/costflow/onedrive-upload.sh"}
CRONS = {"root_cron": ("/var/spool/cron/crontabs/root", 0),
         "ubuntu_cron": ("/var/spool/cron/crontabs/ubuntu", 1000)}


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_uid, info.st_gid, info.st_mode, info.st_nlink)


def _parent(path):
    parent = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        parts = path.split("/")
        if parts[0] or any(part in ("", ".", "..") for part in parts[1:]):
            raise ValueError
        ancestors = []
        cron_path = path in {item[0] for item in CRONS.values()}
        root = os.fstat(parent)
        if root.st_uid != 0 or root.st_mode & 0o022:
            raise ValueError
        ancestors.append((root.st_dev, root.st_ino, root.st_uid, root.st_gid, root.st_mode))
        for index, part in enumerate(parts[1:-1], 1):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=parent)
            os.close(parent)
            parent = child
            info = os.fstat(parent)
            cron_spool = ("/".join(parts[:index+1]) == "/var/spool/cron/crontabs"
                          and info.st_uid == 0 and info.st_gid == 112
                          and stat.S_IMODE(info.st_mode) == 0o1730)
            owners = (0,) if cron_path else (0, 1000)
            if info.st_uid not in owners or (info.st_mode & 0o022 and not cron_spool):
                raise ValueError
            ancestors.append((info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode))
        return parent, parts[-1], ancestors
    except Exception:
        os.close(parent)
        raise


def bounded_file(path, *, limit, owner=0, collect=False):
    """Read one literal caller-selected file internally; main exposes no paths."""
    parent, name, ancestors = _parent(path)
    fd = None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | os.O_CLOEXEC | os.O_NOATIME, dir_fd=parent)
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != owner
                or before.st_mode & 0o022 or before.st_nlink != 1
                or not 0 < before.st_size <= limit):
            raise ValueError
        digest = hashlib.sha256()
        count, header, content = 0, b"", bytearray()
        while True:
            block = os.read(fd, min(65536, limit + 1 - count))
            if not block:
                break
            count += len(block)
            if count > limit:
                raise ValueError
            digest.update(block)
            if len(header) < 8:
                header += block[:8-len(header)]
            if collect:
                content.extend(block)
        if count != before.st_size or _identity(before) != _identity(os.fstat(fd)):
            raise ValueError
        current_parent, current_name, current_ancestors = _parent(path)
        try:
            if (current_ancestors != ancestors
                    or _identity(before) != _identity(os.stat(current_name, dir_fd=current_parent,
                                                               follow_symlinks=False))):
                raise ValueError
        finally:
            os.close(current_parent)
        return {"bytes": count, "sha256": digest.hexdigest(), "stat_unchanged": True}, header, bytes(content)
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)


def schedule_mentions(data):
    matches = []
    for line in data.decode("utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("@"):
            fields = stripped.split(None, 1)
            if len(fields) != 2 or fields[0] not in {
                "@reboot", "@yearly", "@annually", "@monthly", "@weekly", "@daily", "@midnight", "@hourly"
            }:
                continue
            schedule, command = [fields[0]], fields[1]
        else:
            fields = stripped.split(None, 5)
            if len(fields) != 6 or not all(re.fullmatch(r"[0-9*/,-]{1,64}", f) for f in fields[:5]):
                continue
            schedule, command = fields[:5], fields[5]
        if not any(path in command for path in SCRIPTS.values()):
            continue
        tokens = shlex.split(command, comments=True)
        for kind, path in SCRIPTS.items():
            if path in tokens:
                matches.append({"script_kind": kind, "schedule_fields": schedule})
                if len(matches) > 8:
                    raise ValueError
    return matches


def inspect_selected(*, reader=bounded_file):
    results = {"coverage": "unknown", "completion_consistency_source_oracle_verified": False}
    try:
        facts, header, _ = reader(DAILY, limit=256 * 1024**2)
        facts.update({"status": "hash_observation", "format": (
            "zstd_magic" if header.startswith(b"\x28\xb5\x2f\xfd") else
            "pg_custom_magic" if header.startswith(b"PGDMP") else "unrecognized"
        ), "matches_forwarded_size": facts["bytes"] == 174699150,
            "decoded_archive_readability_verified": False})
        results["selected_daily"] = facts
    except Exception:
        results["selected_daily"] = {"status": "blocked", "error": "selected_file_unavailable_or_unsafe"}
    for kind, path in SCRIPTS.items():
        try:
            facts, _, content = reader(path, limit=1024**2, collect=True)
            facts.update({"status": "script_hash_observation", "literal_mentions": {
                token: token.encode() in content for token in ("pg_dump", "pg_dumpall", "_supabase", "age", "zstd", "rclone")
            }, "mentions_are_not_coverage_proof": True})
            results[kind + "_script"] = facts
        except Exception:
            results[kind + "_script"] = {"status": "blocked", "error": "selected_file_unavailable_or_unsafe"}
    for kind, (path, owner) in CRONS.items():
        try:
            facts, _, content = reader(path, limit=65536, owner=owner, collect=True)
        except Exception:
            results[kind] = {"status": "blocked", "error": "selected_file_unavailable_or_unsafe"}
            continue
        facts.update({"status": "cron_hash_observation",
                      "references_are_not_execution_or_effective_schedule_proof": True})
        try:
            facts.update({"schedule_mentions": schedule_mentions(content), "schedule_parse_status": "observed"})
        except Exception:
            facts.update({"schedule_mentions": [], "schedule_parse_status": "blocked",
                          "schedule_error": "selected_schedule_parse_rejected"})
        results[kind] = facts
    return results


def _integer(value):
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError
    return value


def parse_meminfo(data):
    if type(data) is not bytes or len(data) > MAX_MEMINFO_BYTES:
        raise ValueError
    result = {}
    for line in data.decode("ascii").splitlines():
        fields = line.split()
        if fields and fields[0] in {key + ":" for key in MEM_KEYS}:
            key = fields[0][:-1]
            if key in result or len(fields) != 3 or fields[2] != "kB":
                raise ValueError
            if not fields[1].isascii() or not fields[1].isdecimal():
                raise ValueError
            result[key] = _integer(int(fields[1]) * 1024)
    if set(result) != set(MEM_KEYS):
        raise ValueError
    if (result["MemAvailable"] > result["MemTotal"]
            or result["SwapFree"] > result["SwapTotal"]):
        raise ValueError
    return result


def root_capacity(info):
    blocks, free, available, size = (
        _integer(getattr(info, key))
        for key in ("f_blocks", "f_bfree", "f_bavail", "f_frsize")
    )
    if not blocks or not size or available > free or free > blocks:
        raise ValueError
    total_bytes = _integer(blocks * size)
    free_bytes = _integer(available * size)
    # Integer comparison keeps the 65% gate exact; the display is rounded only.
    used_blocks = blocks - available  # Match retained deployment total-free semantics.
    return {
        "total_bytes": total_bytes,
        "available_bytes": free_bytes,
        "usage_percent": round(100 * used_blocks / blocks, 2),
        "minimum_free_bytes": MIN_ROOT_FREE_BYTES,
        "maximum_usage_percent": MAX_ROOT_USAGE_PERCENT,
        "free_floor_passed": free_bytes >= MIN_ROOT_FREE_BYTES,
        "usage_floor_passed": 100 * used_blocks <= MAX_ROOT_USAGE_PERCENT * blocks,
    }


def _read_meminfo():
    with open("/proc/meminfo", "rb") as stream:
        return stream.read(MAX_MEMINFO_BYTES + 1)


def observe(*, read_meminfo=_read_meminfo, statvfs=os.statvfs):
    memory = parse_meminfo(read_meminfo())
    disk = root_capacity(statvfs("/"))
    return {
        "schema": "costflow.same_host_restore_resource_observation.v1",
        # The approved host uses Python3.10, which has no datetime.UTC alias.
        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),  # noqa: UP017
        "status": "resource_observation",
        "root": disk,
        "memory_bytes": memory,
        "deployment_resource_floors_passed": disk["free_floor_passed"] and disk["usage_floor_passed"],
        "restore_admitted": False,
        "remaining_gate": "complete_budget_backup_image_isolation_and_authority_acceptance",
        "docker_backing_store_verified": False,
        "production_backup_changed": False,
        "container_or_database_created": False,
    }


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    try:
        if arguments or (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (0, 0, 0, 0):
            raise ValueError
        os.environ.clear()
        os.chdir("/")
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        record = observe()
        record["local_backup_check"] = inspect_selected()
        result = json.dumps(record, sort_keys=True, separators=(",", ":"))
        if len(result.encode("ascii")) > MAX_OUTPUT_BYTES:
            raise ValueError
    except Exception:
        result = '{"schema":"costflow.same_host_restore_resource_observation.v1","status":"blocked","error":"resource_observation_rejected","restore_admitted":false}'
        print(result)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

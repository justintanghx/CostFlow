import os
from datetime import datetime, timezone
from types import SimpleNamespace

MIN_ROOT_FREE_BYTES = 15 * 1024**3

MAX_ROOT_USAGE_PERCENT = 65

MAX_MEMINFO_BYTES = 8192

MEM_KEYS = ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")

def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_uid, info.st_gid, info.st_mode, info.st_nlink)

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

preflight = SimpleNamespace(_identity=_identity, observe=observe)

"""Fixed daily-backup diagnosis with exact stage/errno/identity predicates.

No arguments, credentials, subprocess, network, repair, copy or DB calls.
Only the fixed daily directory, its bounded allowlisted metadata and at most
one safe current/previous Shanghai-calendar daily file are read.
"""

import errno
import hashlib
import json
import os
import resource
import stat
import sys
from datetime import datetime, timedelta, timezone


COMPONENTS = ("opt", "costflow", "backups", "daily")
OLD_SELECTED = "costflow-20261003.dump.zst"
MAX_ENTRIES = 16
MAX_DUMP_BYTES = 256 * 1024**2
MAX_OUTPUT_BYTES = 8192
SHANGHAI_OFFSET = timezone(timedelta(hours=8))


class Rejected(Exception):
    def __init__(self, phase, *, component=None, predicates=(), error=None, identity=None):
        self.record = {"status": "blocked", "phase": phase,
                       "component_index": component, "rejected_predicates": list(predicates),
                       "errno": error.errno if isinstance(error, OSError) else None,
                       "errno_name": errno.errorcode.get(error.errno, "UNKNOWN_ERRNO")
                       if isinstance(error, OSError) else None}
        if identity is not None:
            self.record["identity"] = metadata(identity)


def metadata(info):
    kind = ("regular" if stat.S_ISREG(info.st_mode) else
            "directory" if stat.S_ISDIR(info.st_mode) else
            "symlink" if stat.S_ISLNK(info.st_mode) else "other")
    return {"kind": kind, "uid": info.st_uid, "gid": info.st_gid,
            "mode": format(stat.S_IMODE(info.st_mode), "04o"), "nlink": info.st_nlink,
            "device": info.st_dev, "inode": info.st_ino,
            "bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns}


def directory_identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode)


def fd_stat(fd, phase):
    try:
        return os.fstat(fd)
    except OSError as error:
        raise Rejected(phase, error=error) from None


def open_directory():
    fd = None
    try:
        try:
            fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError as error:
            raise Rejected("root_open", component=0, error=error) from None
        identities = []
        for index in range(len(COMPONENTS) + 1):
            if index:
                try:
                    child = os.open(COMPONENTS[index - 1], os.O_RDONLY | os.O_DIRECTORY
                                    | os.O_NOFOLLOW | os.O_CLOEXEC
                                    | (os.O_NOATIME if index == len(COMPONENTS) else 0), dir_fd=fd)
                except OSError as error:
                    raise Rejected("parent_open", component=index, error=error) from None
                os.close(fd)
                fd = child
            try:
                info = os.fstat(fd)
            except OSError as error:
                raise Rejected("parent_stat", component=index, error=error) from None
            predicates = []
            if not stat.S_ISDIR(info.st_mode):
                predicates.append("not_directory")
            if info.st_uid not in ((0,) if index == 0 else (0, 1000)):
                predicates.append("parent_uid_not_allowed")
            if info.st_mode & 0o022:
                predicates.append("parent_group_or_other_writable")
            if predicates:
                raise Rejected("parent_predicates", component=index, predicates=predicates, identity=info)
            identities.append(directory_identity(info))
        return fd, identities
    except Rejected:
        if fd is not None:
            os.close(fd)
        raise


def allowed_names(now):
    date = now.astimezone(SHANGHAI_OFFSET).date()
    today = "costflow-" + date.strftime("%Y%m%d") + ".dump.zst"
    previous = "costflow-" + (date - timedelta(days=1)).strftime("%Y%m%d") + ".dump.zst"
    allowed = {OLD_SELECTED, today, previous}
    allowed.update(name + suffix for name in (today, previous) for suffix in (".partial", ".tmp"))
    return today, previous, allowed


def leaf_predicates(info, now):
    predicates = []
    if not stat.S_ISREG(info.st_mode):
        predicates.append("not_regular")
    if info.st_uid != 0:
        predicates.append("leaf_uid_not_root")
    if info.st_mode & 0o022:
        predicates.append("leaf_group_or_other_writable")
    if info.st_nlink != 1:
        predicates.append("leaf_link_count_not_one")
    if info.st_size <= 0:
        predicates.append("empty_file")
    if info.st_size > MAX_DUMP_BYTES:
        predicates.append("byte_limit_exceeded")
    age = now.timestamp() - info.st_mtime_ns / 10**9
    if age > 26 * 3600:
        predicates.append("mtime_older_than_26_hours")
    if age < -60:
        predicates.append("mtime_more_than_60_seconds_future")
    return predicates


def leaf_stat(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except OSError as error:
        rejected = Rejected("leaf_stat", error=error)
        rejected.record["leaf_name"] = name  # Internal callers use the closed allowlist only.
        raise rejected from None


def scan_directory(fd, allowed):
    visible, unrecognized, count = {}, 0, 0
    try:
        with os.scandir(fd) as entries:
            for entry in entries:
                count += 1
                if count > MAX_ENTRIES:
                    rejected = Rejected("directory_scan", predicates=("entry_limit_exceeded",))
                    rejected.record["bounded_scan"] = {"entries_examined": count,
                        "unrecognized_entries": unrecognized, "allowlisted_entries": visible}
                    raise rejected
                if entry.name in allowed:
                    info = leaf_stat(fd, entry.name)
                    visible[entry.name] = {"status": "metadata_observation", "identity": metadata(info)}
                else:
                    unrecognized += 1
    except Rejected as error:
        error.record.setdefault("bounded_scan", {"entries_examined": count,
            "unrecognized_entries": unrecognized, "allowlisted_entries": visible})
        raise
    except OSError as error:
        rejected = Rejected("directory_scan", error=error)
        rejected.record["bounded_scan"] = {"entries_examined": count,
            "unrecognized_entries": unrecognized, "allowlisted_entries": visible}
        raise rejected from None
    return visible, count, unrecognized


def names_snapshot(fd, names):
    result = {}
    for name in sorted(names):
        try:
            result[name] = {"status": "present", "identity": metadata(leaf_stat(fd, name))}
        except Rejected as error:
            if error.record["errno"] != errno.ENOENT:
                raise
            result[name] = {"status": "absent", "phase": "leaf_stat", "errno": errno.ENOENT,
                            "errno_name": "ENOENT"}
    return result


def recheck_directory(parents, before, snapshot):
    current, current_parents = open_directory()
    try:
        if current_parents != parents:
            raise Rejected("parent_chain_recheck", predicates=("ancestor_identity_changed",))
        if preflight._identity(before) != preflight._identity(fd_stat(current, "directory_recheck")):
            raise Rejected("directory_recheck", predicates=("directory_changed_during_observation",))
        if snapshot is not None and names_snapshot(current, snapshot) != snapshot:
            raise Rejected("selection_recheck", predicates=("candidate_or_marker_changed",))
    finally:
        os.close(current)


def hash_selected(directory, name, parents, directory_before, now):
    before = leaf_stat(directory, name)
    predicates = leaf_predicates(before, now)
    if predicates:
        raise Rejected("leaf_predicates", predicates=predicates, identity=before)
    fd = None
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOATIME,
                         dir_fd=directory)
        except OSError as error:
            raise Rejected("leaf_open", error=error, identity=before) from None
        opened = fd_stat(fd, "leaf_open_stat")
        if preflight._identity(before) != preflight._identity(opened):
            raise Rejected("leaf_open_identity", predicates=("leaf_changed_before_open",), identity=opened)
        digest, count, header = hashlib.sha256(), 0, b""
        try:
            while True:
                block = os.read(fd, min(65536, MAX_DUMP_BYTES + 1 - count))
                if not block:
                    break
                count += len(block)
                if count > MAX_DUMP_BYTES or count > before.st_size:
                    raise Rejected("leaf_hash", predicates=("file_grew_during_read",))
                digest.update(block)
                if len(header) < 8:
                    header += block[:8 - len(header)]
        except OSError as error:
            raise Rejected("leaf_hash", error=error) from None
        if count != before.st_size or preflight._identity(before) != preflight._identity(fd_stat(fd, "leaf_fd_recheck")):
            raise Rejected("leaf_fd_recheck", predicates=("leaf_changed_during_read",))
        try:
            current, current_parents = open_directory()
        except Rejected as error:
            error.record["context"] = "after_hash_parent_walk"
            raise
        try:
            if current_parents != parents:
                raise Rejected("parent_chain_recheck", predicates=("ancestor_identity_changed",))
            if preflight._identity(directory_before) != preflight._identity(fd_stat(current, "directory_recheck")):
                raise Rejected("directory_recheck", predicates=("directory_changed_during_observation",))
            if preflight._identity(before) != preflight._identity(leaf_stat(current, name)):
                raise Rejected("path_leaf_recheck", predicates=("path_leaf_identity_changed",))
        finally:
            os.close(current)
        return {"status": "hash_observation", "name": name, "bytes": count,
                "sha256": digest.hexdigest(), "stat_unchanged": True,
                "format": "zstd_magic" if header.startswith(b"\x28\xb5\x2f\xfd") else
                          "pg_custom_magic" if header.startswith(b"PGDMP") else "unrecognized",
                "decoded_readability_completion_consistency_oracle_verified": False}
    finally:
        if fd is not None:
            os.close(fd)


def diagnose(now=None):
    now = now or datetime.now(timezone.utc)  # noqa: UP017 -- native server Python3.10.
    today, previous, allowed = allowed_names(now)
    record = {"directory": "/opt/costflow/backups/daily", "calendar_offset": "+08:00",
              "today_name": today, "previous_name": previous,
              "old_fixed_name": OLD_SELECTED, "restore_admitted": False}
    fd, before, parents, snapshot = None, None, None, None
    try:
        fd, parents = open_directory()
        before = fd_stat(fd, "directory_stat")
        record["directory_identity"] = metadata(before)
        visible, count, unrecognized = scan_directory(fd, allowed)
        record.update(entries_scanned=count, unrecognized_entries=unrecognized, allowlisted_entries=visible)
        snapshot = names_snapshot(fd, allowed)
        if {name: facts["identity"] for name, facts in snapshot.items() if facts["status"] == "present"} != {
                name: facts["identity"] for name, facts in visible.items()}:
            raise Rejected("selection_recheck", predicates=("candidate_changed_since_directory_scan",))
        try:
            old = leaf_stat(fd, OLD_SELECTED)
            record["old_fixed_selection"] = {"status": "metadata_observation", "identity": metadata(old),
                                            "original_reader_rejected_predicates": [p for p in leaf_predicates(old, now)
                                                if not p.startswith("mtime_")],
                                            "current_selection_rejected_predicates": leaf_predicates(old, now)}
            if not record["old_fixed_selection"]["original_reader_rejected_predicates"]:
                old_fd = None
                try:
                    old_fd = os.open(OLD_SELECTED, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                                     | os.O_CLOEXEC | os.O_NOATIME, dir_fd=fd)
                    opened = fd_stat(old_fd, "old_leaf_open_stat")
                    if preflight._identity(old) != preflight._identity(opened):
                        raise Rejected("old_leaf_open_identity", predicates=("leaf_changed_before_open",))
                    record["old_fixed_selection"]["no_payload_read_fd_open_verified"] = True
                except OSError as error:
                    record["old_fixed_selection"]["open_failure"] = Rejected("old_leaf_open", error=error).record
                finally:
                    if old_fd is not None:
                        os.close(old_fd)
        except Rejected as error:
            record["old_fixed_selection"] = error.record
        if any(name + suffix in visible for name in (today, previous) for suffix in (".partial", ".tmp")):
            raise Rejected("selection", predicates=("allowed_incomplete_marker_present",))
        presence = {name: snapshot[name] for name in (today, previous)}
        record["candidate_presence"] = presence
        if preflight._identity(before) != preflight._identity(fd_stat(fd, "directory_recheck")):
            raise Rejected("selection_recheck", predicates=("directory_changed_during_observation",))
        selected = (today if presence[today]["status"] == "present" else
                    previous if presence[previous]["status"] == "present" else None)
        if selected is None:
            raise Rejected("selection", predicates=("no_current_or_previous_candidate",))
        record["selection_reason"] = "today_present" if selected == today else "today_absent_previous_present"
        record["selected_name"] = selected
        record["selected"] = hash_selected(fd, selected, parents, before, now)
        record["status"] = "diagnostic_observation"
    except Rejected as error:
        record.update(status="partial_observation", failure=error.record)
    finally:
        if before is not None:
            try:
                recheck_directory(parents, before, snapshot)
                record["path_binding"] = "full_parent_directory_and_allowlisted_names_revalidated"
            except Rejected as error:
                record["final_revalidation"] = error.record
                record["status"] = "partial_observation"
                if "failure" not in record:
                    record["failure"] = error.record
                # No successful hash survives a changed path or selection condition.
                record.pop("selected", None)
        if fd is not None:
            os.close(fd)
    return record


def main(argv=None):
    try:
        if (sys.argv[1:] if argv is None else argv) or (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (0, 0, 0, 0):
            raise Rejected("startup", predicates=("root_identity_and_no_arguments_required",))
        os.environ.clear()
        try:
            os.chdir("/")
        except OSError as error:
            raise Rejected("startup_chdir", error=error) from None
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
            resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
            resource.setrlimit(resource.RLIMIT_AS, (128 * 1024**2, 128 * 1024**2))
        except OSError as error:
            raise Rejected("startup_limits", error=error) from None
        captured = datetime.now(timezone.utc)  # noqa: UP017 -- native server Python3.10.
        record = {"schema": "costflow.backup_daily_diagnostic.v1",
                  "observed_at": captured.isoformat().replace("+00:00", "Z"),
                  "host_resources": preflight.observe(), "daily": diagnose(captured),
                  "production_backup_changed": False, "container_or_database_created": False,
                  "restore_admitted": False}
        raw = json.dumps(record, sort_keys=True, separators=(",", ":"))
        if len(raw.encode("ascii")) + 1 > MAX_OUTPUT_BYTES:
            raise Rejected("output", predicates=("output_limit_exceeded",))
    except Rejected as error:
        print(json.dumps({"schema": "costflow.backup_daily_diagnostic.v1", "failure": error.record,
                          "restore_admitted": False}, sort_keys=True, separators=(",", ":")))
        return 1
    except Exception:
        print('{"schema":"costflow.backup_daily_diagnostic.v1","failure":{"status":"blocked","phase":"internal","rejected_predicates":["unexpected_internal_failure"]},"restore_admitted":false}')
        return 1
    print(raw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

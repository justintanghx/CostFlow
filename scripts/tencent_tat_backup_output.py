"""Pure, closed output contract for the frozen CostFlow local backup check.

No files, credentials, provider APIs or helper execution are accessed here.
Success includes explicit per-file blocked observations and never admits a
restore. The caller must separately verify command/task identity and exit code.
"""

from __future__ import annotations

import base64
import errno
import json
import math
import re
from datetime import UTC, datetime, timedelta, timezone

MAX_OUTPUT_BYTES = 8192  # Includes the helper's terminating newline.
MAX_INTEGER = 2**63 - 1
MIN_ROOT_FREE_BYTES = 15 * 1024**3
MAX_ROOT_USAGE_PERCENT = 65
FORWARDED_DAILY_BYTES = 174699150
HASH = re.compile(r"[0-9a-f]{64}\Z")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?Z\Z", re.ASCII)
CRON_FIELD = re.compile(r"[0-9*/,-]{1,64}\Z", re.ASCII)
CRON_MACROS = frozenset({
    "@reboot", "@yearly", "@annually", "@monthly", "@weekly", "@daily", "@midnight", "@hourly",
})
MENTIONS = frozenset({"pg_dump", "pg_dumpall", "_supabase", "age", "zstd", "rclone"})
MEM_KEYS = frozenset({"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"})
BASE_FACTS = frozenset({"bytes", "sha256", "stat_unchanged", "status"})


def _require(condition):
    if not condition:
        raise ValueError("ReportInvalid")


def _closed(value, keys):
    _require(type(value) is dict and set(value) == set(keys))
    return value


def _constant(value, expected):
    _require(type(value) is type(expected) and value == expected)


def _integer(value, *, maximum=MAX_INTEGER, minimum=0):
    _require(type(value) is int and minimum <= value <= maximum)


def _pairs(items):
    record = {}
    for key, value in items:
        _require(key not in record)
        record[key] = value
    return record


def _invalid_constant(_value):
    raise ValueError("ReportInvalid")


def _timestamp(value):
    _require(type(value) is str and TIMESTAMP.fullmatch(value) is not None)
    # isoformat() emits no fractional part for zero microseconds, otherwise six digits.
    observed = datetime.fromisoformat(value[:-1] + "+00:00")
    _constant(observed.isoformat().replace("+00:00", "Z"), value)
    return observed.replace(tzinfo=UTC).timestamp()


def _resource(record):
    root = _closed(record["root"], {
        "total_bytes", "available_bytes", "usage_percent", "minimum_free_bytes",
        "maximum_usage_percent", "free_floor_passed", "usage_floor_passed",
    })
    _integer(root["total_bytes"], minimum=1)
    _integer(root["available_bytes"], maximum=root["total_bytes"])
    _constant(root["minimum_free_bytes"], MIN_ROOT_FREE_BYTES)
    _constant(root["maximum_usage_percent"], MAX_ROOT_USAGE_PERCENT)
    usage = root["usage_percent"]
    _require(type(usage) is float and math.isfinite(usage) and 0 <= usage <= 100)
    used = root["total_bytes"] - root["available_bytes"]
    _require(usage == round(100 * used / root["total_bytes"], 2))
    _constant(root["free_floor_passed"], root["available_bytes"] >= MIN_ROOT_FREE_BYTES)
    _constant(root["usage_floor_passed"], 100 * used <= MAX_ROOT_USAGE_PERCENT * root["total_bytes"])
    _constant(record["deployment_resource_floors_passed"],
              root["free_floor_passed"] and root["usage_floor_passed"])
    memory = _closed(record["memory_bytes"], MEM_KEYS)
    for value in memory.values():
        _integer(value)
        _require(value % 1024 == 0)
    _require(memory["MemAvailable"] <= memory["MemTotal"]
             and memory["SwapFree"] <= memory["SwapTotal"])


def _file_facts(record, *, maximum, status):
    _integer(record["bytes"], minimum=1, maximum=maximum)
    _require(type(record["sha256"]) is str and HASH.fullmatch(record["sha256"]) is not None)
    _constant(record["stat_unchanged"], True)
    _constant(record["status"], status)


def _blocked(record):
    _require(type(record) is dict)
    if record.get("status") != "blocked":
        return False
    _closed(record, {"status", "error"})
    _constant(record["status"], "blocked")
    _constant(record["error"], "selected_file_unavailable_or_unsafe")
    return True


def _daily(record):
    if _blocked(record):
        return
    _closed(record, BASE_FACTS | {
        "format", "matches_forwarded_size", "decoded_archive_readability_verified",
    })
    _file_facts(record, maximum=256 * 1024**2, status="hash_observation")
    _require(type(record["format"]) is str and record["format"] in {
        "zstd_magic", "pg_custom_magic", "unrecognized",
    })
    _constant(record["matches_forwarded_size"], record["bytes"] == FORWARDED_DAILY_BYTES)
    _constant(record["decoded_archive_readability_verified"], False)


def _script(record):
    if _blocked(record):
        return
    _closed(record, BASE_FACTS | {"literal_mentions", "mentions_are_not_coverage_proof"})
    _file_facts(record, maximum=1024**2, status="script_hash_observation")
    for value in _closed(record["literal_mentions"], MENTIONS).values():
        _require(type(value) is bool)
    _constant(record["mentions_are_not_coverage_proof"], True)


def _schedule(record):
    _closed(record, {"script_kind", "schedule_fields"})
    _require(type(record["script_kind"]) is str and record["script_kind"] in {"backup", "upload"})
    fields = record["schedule_fields"]
    _require(type(fields) is list)
    if len(fields) == 1:
        _require(type(fields[0]) is str and fields[0] in CRON_MACROS)
    else:
        _require(len(fields) == 5 and all(
            type(value) is str and CRON_FIELD.fullmatch(value) is not None for value in fields
        ))


def _cron(record):
    if _blocked(record):
        return
    blocked_parse = record.get("schedule_parse_status") == "blocked"
    keys = BASE_FACTS | {
        "references_are_not_execution_or_effective_schedule_proof",
        "schedule_mentions", "schedule_parse_status",
    }
    _closed(record, keys | ({"schedule_error"} if blocked_parse else set()))
    _file_facts(record, maximum=65536, status="cron_hash_observation")
    _constant(record["references_are_not_execution_or_effective_schedule_proof"], True)
    mentions = record["schedule_mentions"]
    _require(type(mentions) is list and len(mentions) <= 8)
    if blocked_parse:
        _constant(record["schedule_parse_status"], "blocked")
        _constant(record["schedule_error"], "selected_schedule_parse_rejected")
        _require(not mentions)
    else:
        _constant(record["schedule_parse_status"], "observed")
        for mention in mentions:
            _schedule(mention)


def _validate(encoded, submitted_at, now):
    _require(type(encoded) is str and 0 < len(encoded) <= 4 * ((MAX_OUTPUT_BYTES + 2) // 3))
    data = base64.b64decode(encoded, validate=True)
    _require(0 < len(data) <= MAX_OUTPUT_BYTES and data.count(b"\n") == 1 and data.endswith(b"\n"))
    _require(base64.b64encode(data).decode("ascii") == encoded)
    record = json.loads(data.decode("ascii"), object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    _require(json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
             + b"\n" == data)
    _closed(record, {
        "schema", "status", "observed_at", "root", "memory_bytes", "local_backup_check",
        "deployment_resource_floors_passed", "restore_admitted", "remaining_gate",
        "docker_backing_store_verified", "production_backup_changed", "container_or_database_created",
    })
    _constant(record["schema"], "costflow.same_host_restore_resource_observation.v1")
    _constant(record["status"], "resource_observation")
    _constant(record["remaining_gate"], "complete_budget_backup_image_isolation_and_authority_acceptance")
    for key in ("restore_admitted", "docker_backing_store_verified", "production_backup_changed",
                "container_or_database_created"):
        _constant(record[key], False)
    for point in (submitted_at, now):
        _require(type(point) in (int, float) and math.isfinite(point) and 0 <= point <= 2**53)
    _require(now >= submitted_at)
    observed = _timestamp(record["observed_at"])
    _require(submitted_at - 60 <= observed <= now + 60 and now - observed <= 300)
    _resource(record)
    backup = _closed(record["local_backup_check"], {
        "coverage", "completion_consistency_source_oracle_verified", "selected_daily",
        "backup_script", "upload_script", "root_cron", "ubuntu_cron",
    })
    _constant(backup["coverage"], "unknown")
    _constant(backup["completion_consistency_source_oracle_verified"], False)
    _daily(backup["selected_daily"])
    for key in ("backup_script", "upload_script"):
        _script(backup[key])
    for key in ("root_cron", "ubuntu_cron"):
        _cron(backup[key])
    return record


def validate_report(encoded, submitted_at, now):
    """Return a validated observation or raise only ValueError('ReportInvalid').

    Time arguments are UTC Unix seconds. Rejections never retain a raw parser
    exception as their cause/context, print anything, or return payload text.
    """
    try:
        return _validate(encoded, submitted_at, now)
    except Exception:
        pass
    raise ValueError("ReportInvalid")


# The new saved body is fixed, but its Shanghai calendar day is captured once.
# Reuse the old resource predicates; do not accept arbitrary diagnostic strings.
DAILY_PHASES = frozenset({
    "root_open", "parent_open", "parent_stat", "parent_predicates", "directory_stat",
    "leaf_stat", "directory_scan", "parent_chain_recheck", "directory_recheck",
    "selection_recheck", "leaf_predicates", "leaf_open", "leaf_open_stat",
    "leaf_open_identity", "leaf_hash", "leaf_fd_recheck", "path_leaf_recheck",
    "old_leaf_open_stat", "old_leaf_open_identity", "old_leaf_open", "selection",
})
DAILY_PREDICATES = frozenset({
    "not_directory", "parent_uid_not_allowed", "parent_group_or_other_writable",
    "not_regular", "leaf_uid_not_root", "leaf_group_or_other_writable",
    "leaf_link_count_not_one", "empty_file", "byte_limit_exceeded",
    "mtime_older_than_26_hours", "mtime_more_than_60_seconds_future",
    "entry_limit_exceeded", "ancestor_identity_changed", "directory_changed_during_observation",
    "candidate_or_marker_changed", "leaf_changed_before_open", "file_grew_during_read",
    "leaf_changed_during_read", "path_leaf_identity_changed", "candidate_changed_since_directory_scan",
    "allowed_incomplete_marker_present", "no_current_or_previous_candidate",
})


def _metadata(value):
    _closed(value, {"kind", "uid", "gid", "mode", "nlink", "device", "inode", "bytes", "mtime_ns", "ctime_ns"})
    _require(value["kind"] in {"regular", "directory", "symlink", "other"})
    _require(type(value["mode"]) is str and re.fullmatch(r"[0-7]{4}", value["mode"]) is not None)
    for key in set(value) - {"kind", "mode"}:
        _integer(value[key])


def _predicates(value):
    _require(type(value) is list and len(value) <= len(DAILY_PREDICATES))
    _require(all(type(item) is str and item in DAILY_PREDICATES for item in value))
    _require(len(set(value)) == len(value))


def _entries(value, names):
    _require(type(value) is dict and set(value) <= names)
    for item in value.values():
        _closed(item, {"status", "identity"})
        _constant(item["status"], "metadata_observation")
        _metadata(item["identity"])


def _failure(value, names):
    required = {"status", "phase", "component_index", "rejected_predicates", "errno", "errno_name"}
    optional = {"identity", "leaf_name", "bounded_scan", "context"}
    _require(type(value) is dict and required <= set(value) <= required | optional)
    _constant(value["status"], "blocked")
    _require(type(value["phase"]) is str and value["phase"] in DAILY_PHASES)
    if value["component_index"] is not None:
        _integer(value["component_index"], maximum=4)
    _predicates(value["rejected_predicates"])
    if value["errno"] is None:
        _constant(value["errno_name"], None)
        _require(bool(value["rejected_predicates"]))
    else:
        _integer(value["errno"], minimum=1, maximum=4095)
        _constant(value["errno_name"], errno.errorcode.get(value["errno"], "UNKNOWN_ERRNO"))
    if "identity" in value:
        _metadata(value["identity"])
    if "leaf_name" in value:
        _require(type(value["leaf_name"]) is str and value["leaf_name"] in names)
    if "context" in value:
        _constant(value["context"], "after_hash_parent_walk")
    if "bounded_scan" in value:
        scan = _closed(value["bounded_scan"], {"entries_examined", "unrecognized_entries", "allowlisted_entries"})
        _integer(scan["entries_examined"], maximum=17)
        _integer(scan["unrecognized_entries"], maximum=scan["entries_examined"])
        _entries(scan["allowlisted_entries"], names)


def _daily_observation(value, observed):
    required = {"directory", "calendar_offset", "today_name", "previous_name", "old_fixed_name", "restore_admitted", "status"}
    optional = {"directory_identity", "entries_scanned", "unrecognized_entries", "allowlisted_entries",
                "old_fixed_selection", "candidate_presence", "selection_reason", "selected_name", "selected",
                "path_binding", "failure", "final_revalidation"}
    _require(type(value) is dict and required <= set(value) <= required | optional)
    date = datetime.fromtimestamp(observed, timezone(timedelta(hours=8))).date()
    today = "costflow-" + date.strftime("%Y%m%d") + ".dump.zst"
    previous = "costflow-" + (date - timedelta(days=1)).strftime("%Y%m%d") + ".dump.zst"
    old = "costflow-20261003.dump.zst"
    names = {old, today, previous} | {name + suffix for name in (today, previous) for suffix in (".tmp", ".partial")}
    for key, expected in {"directory": "/opt/costflow/backups/daily", "calendar_offset": "+08:00",
                          "today_name": today, "previous_name": previous, "old_fixed_name": old,
                          "restore_admitted": False}.items():
        _constant(value[key], expected)
    _require(value["status"] in {"diagnostic_observation", "partial_observation"})
    if "directory_identity" in value:
        _metadata(value["directory_identity"])
    if "entries_scanned" in value:
        _integer(value["entries_scanned"], maximum=16)
        _integer(value["unrecognized_entries"], maximum=value["entries_scanned"])
        _entries(value["allowlisted_entries"], names)
        _constant(value["entries_scanned"], value["unrecognized_entries"] + len(value["allowlisted_entries"]))
    else:
        _require(not {"unrecognized_entries", "allowlisted_entries"} & set(value))
    if "old_fixed_selection" in value:
        old_facts = value["old_fixed_selection"]
        if old_facts.get("status") == "blocked":
            _failure(old_facts, names)
        else:
            required_old = {"status", "identity", "original_reader_rejected_predicates", "current_selection_rejected_predicates"}
            _require(required_old <= set(old_facts) <= required_old | {"no_payload_read_fd_open_verified", "open_failure"})
            _constant(old_facts["status"], "metadata_observation")
            _metadata(old_facts["identity"])
            for key in ("original_reader_rejected_predicates", "current_selection_rejected_predicates"):
                _predicates(old_facts[key])
            if "no_payload_read_fd_open_verified" in old_facts:
                _constant(old_facts["no_payload_read_fd_open_verified"], True)
            if "open_failure" in old_facts:
                _failure(old_facts["open_failure"], names)
    if "candidate_presence" in value:
        for item in _closed(value["candidate_presence"], {today, previous}).values():
            if item.get("status") == "present":
                _closed(item, {"status", "identity"})
                _metadata(item["identity"])
            else:
                _closed(item, {"status", "phase", "errno", "errno_name"})
                for key, expected in {"status": "absent", "phase": "leaf_stat", "errno": errno.ENOENT, "errno_name": "ENOENT"}.items():
                    _constant(item[key], expected)
    if "selected_name" in value:
        _require(value["selected_name"] in {today, previous})
        _require("candidate_presence" in value)
        reason = "today_present" if value["selected_name"] == today else "today_absent_previous_present"
        _constant(value["selection_reason"], reason)
        _constant(value["candidate_presence"][value["selected_name"]]["status"], "present")
        if reason != "today_present":
            _constant(value["candidate_presence"][today]["status"], "absent")
    else:
        _require("selection_reason" not in value)
    if "selected" in value:
        _constant(value["status"], "diagnostic_observation")
        selected = _closed(value["selected"], BASE_FACTS | {"name", "format", "decoded_readability_completion_consistency_oracle_verified"})
        _constant(selected["name"], value["selected_name"])
        _file_facts(selected, maximum=256 * 1024**2, status="hash_observation")
        _require(selected["format"] in {"zstd_magic", "pg_custom_magic", "unrecognized"})
        _constant(selected["decoded_readability_completion_consistency_oracle_verified"], False)
        identity = value["candidate_presence"][selected["name"]]["identity"]
        _require(identity["kind"] == "regular" and identity["uid"] == 0
                 and not int(identity["mode"], 8) & 0o022 and identity["nlink"] == 1)
        _constant(identity["bytes"], selected["bytes"])
        _require(-60 <= observed - identity["mtime_ns"] / 10**9 <= 26 * 3600)
        _constant(value["allowlisted_entries"][selected["name"]]["identity"], identity)
        _require(not any(name + suffix in value["allowlisted_entries"]
                         for name in (today, previous) for suffix in (".tmp", ".partial")))
    if "path_binding" in value:
        _constant(value["path_binding"], "full_parent_directory_and_allowlisted_names_revalidated")
    if value["status"] == "diagnostic_observation":
        _require("selected" in value and "path_binding" in value and "failure" not in value and "final_revalidation" not in value)
    else:
        _require("failure" in value and "selected" not in value)
    for key in ("failure", "final_revalidation"):
        if key in value:
            _failure(value[key], names)


def validate_daily_report(encoded, submitted_at, now):
    """Closed output profile for the single deferred Content update; no I/O."""
    try:
        _require(type(encoded) is str and 0 < len(encoded) <= 4 * ((MAX_OUTPUT_BYTES + 2) // 3))
        raw = base64.b64decode(encoded, validate=True)
        _require(0 < len(raw) <= MAX_OUTPUT_BYTES and raw.count(b"\n") == 1 and raw.endswith(b"\n"))
        _constant(base64.b64encode(raw).decode("ascii"), encoded)
        value = json.loads(raw.decode("ascii"), object_pairs_hook=_pairs, parse_constant=_invalid_constant)
        _constant(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n", raw)
        _closed(value, {"schema", "observed_at", "host_resources", "daily", "production_backup_changed", "container_or_database_created", "restore_admitted"})
        _constant(value["schema"], "costflow.backup_daily_diagnostic.v1")
        for key in ("production_backup_changed", "container_or_database_created", "restore_admitted"):
            _constant(value[key], False)
        for point in (submitted_at, now):
            _require(type(point) in (int, float) and math.isfinite(point) and 0 <= point <= 2**53)
        _require(now >= submitted_at)
        observed = _timestamp(value["observed_at"])
        _require(submitted_at - 60 <= observed <= now + 60 and now - observed <= 300)
        host = value["host_resources"]
        _closed(host, {"schema", "status", "observed_at", "root", "memory_bytes", "deployment_resource_floors_passed",
                       "restore_admitted", "remaining_gate", "docker_backing_store_verified", "production_backup_changed", "container_or_database_created"})
        _constant(host["schema"], "costflow.same_host_restore_resource_observation.v1")
        _constant(host["status"], "resource_observation")
        _constant(host["remaining_gate"], "complete_budget_backup_image_isolation_and_authority_acceptance")
        _require(abs(_timestamp(host["observed_at"]) - observed) <= 60)
        for key in ("restore_admitted", "docker_backing_store_verified", "production_backup_changed", "container_or_database_created"):
            _constant(host[key], False)
        _resource(host)
        _daily_observation(value["daily"], observed)
        return value
    except Exception:
        pass
    raise ValueError("ReportInvalid")

"""Pure, closed output contract for the frozen CostFlow local backup check.

No files, credentials, provider APIs or helper execution are accessed here.
Success includes explicit per-file blocked observations and never admits a
restore. The caller must separately verify command/task identity and exit code.
"""

from __future__ import annotations

import base64
import json
import math
import re
from datetime import UTC, datetime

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

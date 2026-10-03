import base64
import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from scripts import ops_same_host_restore_preflight as helper
from scripts import tencent_tat_backup_output as mod

NOW = datetime(2026, 10, 3, 16, 16, tzinfo=UTC).timestamp()
SENTINEL = "private-sentinel-do-not-render"


def observation():
    record = helper.observe(
        read_meminfo=lambda: b"MemTotal: 4194304 kB\nMemAvailable: 1732800 kB\n"
                            b"SwapTotal: 2097152 kB\nSwapFree: 200 kB\n",
        statvfs=lambda _: SimpleNamespace(f_blocks=40 * 1024**3, f_bfree=13 * 1024**3,
                                         f_bavail=13 * 1024**3, f_frsize=1),
    )
    record["observed_at"] = "2026-10-03T16:16:00.123456Z"

    def reader(path, **_options):
        if path == helper.DAILY:
            body, size = b"PGDMP", 174699150
        elif path in helper.SCRIPTS.values():
            body = f"pg_dump pg_dumpall _supabase age zstd rclone {SENTINEL}".encode()
            size = len(body)
        else:
            body = (f"TOKEN={SENTINEL}\n0 */2 * * * /opt/costflow/backup.sh\n"
                    f"@daily /opt/costflow/onedrive-upload.sh --secret {SENTINEL}\n").encode()
            size = len(body)
        return {"bytes": size, "sha256": hashlib.sha256(body).hexdigest(), "stat_unchanged": True}, body[:8], body

    record["local_backup_check"] = helper.inspect_selected(reader=reader)
    return record


def wire(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def encoded(record):
    return base64.b64encode(wire(record)).decode("ascii")


def reject(data, *, submitted=NOW - 1, now=NOW + 1):
    with pytest.raises(ValueError) as raised:
        mod.validate_report(data, submitted, now)
    assert raised.value.args == ("ReportInvalid",)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert SENTINEL not in str(raised.value)


def at(record, path):
    for key in path:
        record = record[key]
    return record


def dictionary_paths(value, path=()):
    if isinstance(value, dict):
        yield path
        for key, child in value.items():
            yield from dictionary_paths(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from dictionary_paths(child, (*path, index))


def boolean_paths(value, path=()):
    if type(value) is bool:
        yield path
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from boolean_paths(child, (*path, key))


def test_actual_helper_synthetic_success_has_no_payload_and_admits_no_restore(capsys):
    record = observation()
    accepted = mod.validate_report(encoded(record), NOW - 1, NOW + 1)
    assert accepted == record
    assert accepted["restore_admitted"] is False
    assert accepted["deployment_resource_floors_passed"] is False
    assert accepted["local_backup_check"]["coverage"] == "unknown"
    assert SENTINEL not in json.dumps(accepted)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("file", ["selected_daily", "backup_script", "upload_script", "root_cron", "ubuntu_cron", "all"])
def test_explicit_selected_file_blocked_states_are_accepted(file):
    record = observation()
    keys = ("selected_daily", "backup_script", "upload_script", "root_cron", "ubuntu_cron") if file == "all" else (file,)
    for key in keys:
        record["local_backup_check"][key] = {"status": "blocked", "error": "selected_file_unavailable_or_unsafe"}
    assert mod.validate_report(encoded(record), NOW - 1, NOW + 1) == record


@pytest.mark.parametrize("file", ["root_cron", "ubuntu_cron"])
def test_cron_hash_survives_constant_parse_failure(file):
    record = observation()
    cron = record["local_backup_check"][file]
    cron.update(schedule_parse_status="blocked", schedule_mentions=[], schedule_error="selected_schedule_parse_rejected")
    assert mod.validate_report(encoded(record), NOW - 1, NOW + 1) == record
    cron["schedule_mentions"] = [{"script_kind": "backup", "schedule_fields": ["@daily"]}]
    reject(encoded(record))


@pytest.mark.parametrize("path", list(dictionary_paths(observation())))
@pytest.mark.parametrize("mutation", ["extra", "missing"])
def test_all_nested_observed_dictionaries_are_closed(path, mutation):
    record = observation()
    item = at(record, path)
    if mutation == "extra":
        item[SENTINEL] = SENTINEL
    else:
        item.pop(next(iter(item)))
    reject(encoded(record))


@pytest.mark.parametrize("path", list(boolean_paths(observation())))
@pytest.mark.parametrize("value", [0, 1, None, "false"])
def test_booleans_never_accept_integer_or_string_substitutes(path, value):
    record = observation()
    at(record, path[:-1])[path[-1]] = value
    reject(encoded(record))


@pytest.mark.parametrize("path", [
    ("root", "total_bytes"), ("root", "available_bytes"), ("root", "minimum_free_bytes"),
    ("root", "maximum_usage_percent"), ("memory_bytes", "MemAvailable"),
    ("local_backup_check", "selected_daily", "bytes"),
])
@pytest.mark.parametrize("value", [True, -1, 2**63, 1.0, "1024"])
def test_integer_bounds_and_types(path, value):
    record = observation()
    at(record, path[:-1])[path[-1]] = value
    reject(encoded(record))


@pytest.mark.parametrize("file,limit", [
    ("selected_daily", 256 * 1024**2), ("backup_script", 1024**2),
    ("upload_script", 1024**2), ("root_cron", 65536), ("ubuntu_cron", 65536),
])
def test_exact_file_byte_caps(file, limit):
    record = observation()
    facts = record["local_backup_check"][file]
    for size in (1, limit):
        facts["bytes"] = size
        if file == "selected_daily":
            facts["matches_forwarded_size"] = False
        assert mod.validate_report(encoded(record), NOW - 1, NOW + 1) == record
    for size in (0, limit + 1):
        facts["bytes"] = size
        reject(encoded(record))


@pytest.mark.parametrize("hash_value", ["A" * 64, "a" * 63, "a" * 65, "g" * 64, 1, None, SENTINEL])
def test_only_lowercase_full_sha256_is_accepted(hash_value):
    record = observation()
    record["local_backup_check"]["selected_daily"]["sha256"] = hash_value
    reject(encoded(record))


@pytest.mark.parametrize("path,value", [
    (("restore_admitted",), True), (("status",), "blocked"),
    (("local_backup_check", "coverage"), "verified"),
    (("root", "usage_percent"), 65.0), (("root", "usage_percent"), 67),
    (("root", "available_bytes"), 50 * 1024**3),
    (("memory_bytes", "MemAvailable"), 8 * 1024**3),
    (("memory_bytes", "SwapFree"), 8 * 1024**3), (("memory_bytes", "SwapFree"), 1),
    (("local_backup_check", "selected_daily", "matches_forwarded_size"), False),
    (("local_backup_check", "selected_daily", "format"), SENTINEL),
    (("local_backup_check", "root_cron", "schedule_parse_status"), "unknown"),
])
def test_false_success_and_resource_inconsistency_are_rejected(path, value):
    record = observation()
    at(record, path[:-1])[path[-1]] = value
    reject(encoded(record))


def test_deployment_flag_follows_both_floors_without_admitting_restore():
    record = observation()
    root = record["root"]
    root.update(available_bytes=20 * 1024**3, usage_percent=50.0,
                free_floor_passed=True, usage_floor_passed=True)
    record["deployment_resource_floors_passed"] = True
    assert mod.validate_report(encoded(record), NOW - 1, NOW + 1)["restore_admitted"] is False
    root["usage_floor_passed"] = False
    reject(encoded(record))


@pytest.mark.parametrize("macro", sorted(mod.CRON_MACROS))
def test_exact_helper_cron_macros(macro):
    record = observation()
    record["local_backup_check"]["root_cron"]["schedule_mentions"] = [
        {"script_kind": "upload", "schedule_fields": [macro]},
    ]
    assert mod.validate_report(encoded(record), NOW - 1, NOW + 1) == record


@pytest.mark.parametrize("entry", [
    {"script_kind": "other", "schedule_fields": ["@daily"]},
    {"script_kind": "backup", "schedule_fields": ["@other"]},
    {"script_kind": "backup", "schedule_fields": [SENTINEL]},
    {"script_kind": "backup", "schedule_fields": ["*", "*", "*", "*", "x"]},
    {"script_kind": "backup", "schedule_fields": ["1" * 65, "*", "*", "*", "*"]},
    {"script_kind": "backup", "schedule_fields": [1, "*", "*", "*", "*"]},
    {"script_kind": "backup", "schedule_fields": []},
    {"script_kind": "backup", "schedule_fields": ["*", "*"]},
    {"script_kind": "backup", "schedule_fields": ["@daily"], "command": SENTINEL},
])
def test_schedule_data_never_accepts_commands_or_unbounded_fields(entry):
    record = observation()
    record["local_backup_check"]["root_cron"]["schedule_mentions"] = [entry]
    reject(encoded(record))


def test_schedule_count_cap_and_blocked_schema_are_closed():
    record = observation()
    cron = record["local_backup_check"]["root_cron"]
    entry = {"script_kind": "backup", "schedule_fields": ["@daily"]}
    cron["schedule_mentions"] = [entry] * 8
    assert mod.validate_report(encoded(record), NOW - 1, NOW + 1) == record
    cron["schedule_mentions"] = [entry] * 9
    reject(encoded(record))
    cron.update(schedule_parse_status="blocked", schedule_mentions=[], schedule_error=SENTINEL)
    reject(encoded(record))
    record["local_backup_check"]["root_cron"] = {"status": "blocked", "error": SENTINEL}
    reject(encoded(record))
    record["local_backup_check"]["root_cron"].update(error="selected_file_unavailable_or_unsafe", bytes=10)
    reject(encoded(record))


@pytest.mark.parametrize("observed,submitted,now", [
    ("2026-10-03T16:15:00Z", NOW, NOW),
    ("2026-10-03T16:17:00Z", NOW, NOW),
    ("2026-10-03T16:11:00Z", NOW - 300, NOW),
    ("2026-10-03T16:16:00.123456Z", NOW, NOW + 1),
])
def test_freshness_inclusive_boundaries_and_microseconds(observed, submitted, now):
    record = observation()
    record["observed_at"] = observed
    assert mod.validate_report(encoded(record), submitted, now) == record


@pytest.mark.parametrize("observed,submitted,now", [
    ("2026-10-03T16:14:59.999999Z", NOW, NOW),
    ("2026-10-03T16:17:00.000001Z", NOW, NOW),
    ("2026-10-03T16:10:59.999999Z", NOW - 300, NOW),
    ("2026-10-03T16:16:00Z", NOW + 1, NOW),
    ("2026-10-03T16:16:00Z", True, NOW),
    ("2026-10-03T16:16:00Z", NOW, float("nan")),
    ("2026-10-03T16:16:00Z", NOW, float("inf")),
])
def test_stale_future_clock_rollback_and_invalid_time_arguments(observed, submitted, now):
    record = observation()
    record["observed_at"] = observed
    reject(encoded(record), submitted=submitted, now=now)


@pytest.mark.parametrize("observed", [
    SENTINEL, "2026-10-03 16:16:00Z", "2026-10-03T16:16:00+00:00",
    "2026-10-03T16:16:00.1Z", "2026-10-03T16:16:00.000000Z",
    "2026-02-30T16:16:00Z", "2026-10-03T16:16:60Z", 123, None,
])
def test_exact_helper_timestamp_format(observed):
    record = observation()
    record["observed_at"] = observed
    reject(encoded(record))


@pytest.mark.parametrize("data", [
    None, b"e30K", "", "%%%", "e30K\n", "W10K", "bm90LWpzb24K",
    base64.b64encode((SENTINEL + "\n").encode()).decode(),
    base64.b64encode(b"[" * 2000 + b"]" * 2000 + b"\n").decode(),
    base64.b64encode(b"{}\n" + b" " * 8190).decode(),
])
def test_malformed_transport_and_parser_failures_are_constant(data, capsys):
    reject(data)
    assert capsys.readouterr().out == ""
    assert capsys.readouterr().err == ""


def test_wire_format_rejects_noncanonical_json_newlines_and_base64():
    record = observation()
    raw = wire(record)
    variants = [raw[:-1], raw + b"\n", raw.replace(b",", b", ", 1),
                json.dumps(record, separators=(",", ":")).encode() + b"\n",
                b"\xef\xbb\xbf" + raw,
                raw.replace(b'"coverage":"unknown"', '"coverage":"秘密"'.encode())]
    for data in variants:
        reject(base64.b64encode(data).decode())
    reject(encoded(record) + "=")


@pytest.mark.parametrize("fragment", [
    b'"coverage":"unknown","coverage":"unknown"',
    b'"coverage":NaN', b'"coverage":Infinity', b'"coverage":-Infinity',
    b'"coverage":1e400',
])
def test_duplicate_keys_and_nonfinite_json_are_rejected(fragment):
    raw = wire(observation()).replace(b'"coverage":"unknown"', fragment)
    reject(base64.b64encode(raw).decode())


def test_top_level_blocked_helper_output_is_not_a_success():
    reject(encoded({"schema": "costflow.same_host_restore_resource_observation.v1",
                    "status": "blocked", "error": "resource_observation_rejected", "restore_admitted": False}))


def test_wire_bound_includes_newline_and_stays_independent_of_helper_frozen_bytes():
    assert mod.MAX_OUTPUT_BYTES == helper.MAX_OUTPUT_BYTES == 8192
    assert len(wire(observation())) < mod.MAX_OUTPUT_BYTES
    record = observation()
    for key in ("root_cron", "ubuntu_cron"):
        record["local_backup_check"][key]["schedule_mentions"] = [
            {"script_kind": "backup", "schedule_fields": ["1" * 64] * 5},
        ] * 8
    assert len(wire(record)) > mod.MAX_OUTPUT_BYTES
    reject(encoded(record))


@pytest.mark.parametrize("size", [8191, 8192, 8193])
def test_exact_wire_limit_with_otherwise_valid_observation(size):
    record = observation()
    for key in ("root_cron", "ubuntu_cron"):
        record["local_backup_check"][key]["schedule_mentions"] = [
            {"script_kind": "backup", "schedule_fields": ["1" * 64 for _ in range(5)]}
            for _ in range(8)
        ]
    excess = len(wire(record)) - size
    for key in ("root_cron", "ubuntu_cron"):
        for item in record["local_backup_check"][key]["schedule_mentions"]:
            for index, field in enumerate(item["schedule_fields"]):
                remove = min(excess, len(field) - 1)
                item["schedule_fields"][index] = field[:len(field) - remove]
                excess -= remove
    assert excess == 0
    assert len(wire(record)) == size
    if size <= mod.MAX_OUTPUT_BYTES:
        assert mod.validate_report(encoded(record), NOW - 1, NOW + 1) == record
    else:
        reject(encoded(record))


def test_rejection_discards_parser_exception_context(monkeypatch):
    def bad_parser(*_args, **_kwargs):
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr(mod.json, "loads", bad_parser)
    reject(encoded(observation()))

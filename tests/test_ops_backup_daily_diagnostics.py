import base64
import copy
import errno
import hashlib
import json
import os
import stat
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ops_backup_daily_diagnostics as mod
from scripts import ops_same_host_restore_preflight as preflight
from scripts import tencent_tat_backup_output as wire_profile

NOW = datetime(2026, 10, 3, 16, 41, 33, tzinfo=UTC)
TODAY = "costflow-20261004.dump.zst"
PREVIOUS = "costflow-20261003.dump.zst"
PAYLOAD = b"\x28\xb5\x2f\xfd-synthetic-private-sentinel"


@pytest.fixture
def daily(monkeypatch):
    base = Path(__file__).resolve().parents[1] / ".pytest_cache"
    base.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="daily-diagnostic-", dir=base))
    monkeypatch.setattr(mod, "COMPONENTS", tuple(directory.parts[1:]))
    original_stat, original_fstat = os.stat, os.fstat
    fixture_uid = os.getuid()
    root = original_stat("/")

    def namespace(info):
        values = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
        if info.st_uid == fixture_uid or (info.st_dev, info.st_ino) == (root.st_dev, root.st_ino):
            values["st_uid"] = 0
        return SimpleNamespace(**values)

    # The non-root executor maps only fixture ownership. Native isolated
    # Ubuntu/root fixtures separately qualify the unmodified ownership path.
    monkeypatch.setattr(mod.os, "stat", lambda *a, **kw: namespace(original_stat(*a, **kw)))
    monkeypatch.setattr(mod.os, "fstat", lambda *a, **kw: namespace(original_fstat(*a, **kw)))

    def create(name, *, payload=PAYLOAD, mode=0o644, age=60):
        path = directory / name
        path.write_bytes(payload)
        path.chmod(mode)
        timestamp = (NOW - timedelta(seconds=age)).timestamp()
        os.utime(path, (timestamp, timestamp))
        return path

    return directory, create


def test_one_captured_shanghai_date_without_environment_timezone(monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    assert mod.allowed_names(NOW)[:2] == (TODAY, PREVIOUS)
    before = NOW.replace(hour=15, minute=59, second=59)
    assert mod.allowed_names(before)[:2] == (PREVIOUS, "costflow-20261002.dump.zst")


def test_current_hash_only_and_unknown_names_never_emitted(daily):
    _, create = daily
    create(TODAY)
    create(PREVIOUS)
    create("PRIVATE-UNRECOGNIZED-NAME")
    result = mod.diagnose(NOW)
    assert result["status"] == "diagnostic_observation"
    assert result["selected"]["name"] == TODAY
    assert result["selected"]["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
    assert result["unrecognized_entries"] == 1
    assert "PRIVATE" not in json.dumps(result)
    assert result["path_binding"] == "full_parent_directory_and_allowlisted_names_revalidated"
    assert result["selected"]["decoded_readability_completion_consistency_oracle_verified"] is False


def test_previous_requires_explicit_enoent(daily):
    _, create = daily
    create(PREVIOUS)
    result = mod.diagnose(NOW)
    assert result["selection_reason"] == "today_absent_previous_present"
    assert result["candidate_presence"][TODAY]["errno"] == errno.ENOENT
    assert result["selected"]["name"] == PREVIOUS


def diagnostic_wire_record(diagnosis):
    host = preflight.observe(
        read_meminfo=lambda: b"MemTotal: 4194304 kB\nMemAvailable: 1732776 kB\nSwapTotal: 2097152 kB\nSwapFree: 200 kB\n",
        statvfs=lambda _: SimpleNamespace(f_blocks=40 * 1024**3, f_bfree=13 * 1024**3, f_bavail=13 * 1024**3, f_frsize=1))
    host["observed_at"] = NOW.isoformat().replace("+00:00", "Z")
    # Fixture path relocation never changes the production wire directory.
    return {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": host["observed_at"],
            "host_resources": host, "daily": diagnosis, "production_backup_changed": False,
            "container_or_database_created": False, "restore_admitted": False}


def wire_record(value):
    return base64.b64encode((json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()).decode()


@pytest.mark.parametrize("scenario", ["today", "previous", "missing", "unsafe", "marker", "overflow", "errno"])
def test_new_wire_profile_accepts_real_retained_daily_helper_results(daily, monkeypatch, scenario):
    _, create = daily
    if scenario not in {"missing", "previous"}:
        create(TODAY, mode=0o664 if scenario == "unsafe" else 0o644)
    if scenario == "previous":
        create(PREVIOUS)
    if scenario == "marker":
        create(TODAY + ".tmp")
    if scenario == "overflow":
        for index in range(17):
            create("PRIVATE-NAME-" + str(index))
    if scenario == "errno":
        original = mod.os.open
        def open_file(name, *args, **kwargs):
            if name == TODAY:
                raise PermissionError(errno.EACCES, "PRIVATE-PAYLOAD")
            return original(name, *args, **kwargs)
        monkeypatch.setattr(mod.os, "open", open_file)
    record = diagnostic_wire_record(mod.diagnose(NOW))
    result = wire_profile.validate_daily_report(wire_record(record), NOW.timestamp() - 1, NOW.timestamp() + 1)
    assert result == record and result["restore_admitted"] is False
    assert "PRIVATE" not in json.dumps(result)
    if scenario in {"today", "previous"}:
        assert result["daily"]["selected"]["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
    else:
        assert result["daily"]["status"] == "partial_observation"


@pytest.mark.parametrize("change", ["calendar", "selection", "false_claim", "errno", "extra_field", "unsafe_filename", "stale"])
def test_new_wire_profile_rejects_unbound_or_unclosed_diagnostics(daily, change):
    _, create = daily
    create(TODAY)
    value = copy.deepcopy(diagnostic_wire_record(mod.diagnose(NOW)))
    now = NOW.timestamp() + 1
    if change == "calendar":
        value["daily"]["today_name"] = PREVIOUS
    elif change == "selection":
        value["daily"]["selected_name"] = PREVIOUS
    elif change == "false_claim":
        value["restore_admitted"] = True
    elif change == "errno":
        value["daily"]["old_fixed_selection"]["errno_name"] = "PRIVATE-ERROR"
    elif change == "extra_field":
        value["daily"]["selected"]["raw_dump"] = "PRIVATE-PAYLOAD"
    elif change == "unsafe_filename":
        value["daily"]["allowlisted_entries"]["PRIVATE-FILE"] = value["daily"]["allowlisted_entries"].pop(TODAY)
    else:
        now += 301
    with pytest.raises(ValueError, match="^ReportInvalid$") as raised:
        wire_profile.validate_daily_report(wire_record(value), NOW.timestamp() - 1, now)
    assert raised.value.__context__ is None and raised.value.__cause__ is None


@pytest.mark.parametrize("bad", ["permissions", "symlink", "hardlink", "empty", "stale", "future", "oversize"])
def test_present_bad_current_never_reads_previous(daily, monkeypatch, bad):
    directory, create = daily
    previous = create(PREVIOUS)
    current = create(TODAY)
    if bad == "permissions":
        current.chmod(0o664)
    elif bad == "symlink":
        current.unlink()
        current.symlink_to(previous)
    elif bad == "hardlink":
        os.link(current, directory / "unrelated-link")
    elif bad == "empty":
        current.write_bytes(b"")
    elif bad == "stale":
        create(TODAY, age=26 * 3600 + 1)
    elif bad == "future":
        create(TODAY, age=-61)
    else:
        with current.open("wb") as stream:
            stream.truncate(mod.MAX_DUMP_BYTES + 1)
    monkeypatch.setattr(mod.os, "read", lambda *_: pytest.fail("unsafe current must not trigger any hash"))
    result = mod.diagnose(NOW)
    assert result["status"] == "partial_observation"
    assert result["failure"]["phase"] == "leaf_predicates"
    assert result["failure"]["rejected_predicates"]
    assert "selected" not in result


@pytest.mark.parametrize("marker", [TODAY + ".tmp", TODAY + ".partial", PREVIOUS + ".tmp"])
def test_incomplete_markers_block_without_hash(daily, monkeypatch, marker):
    _, create = daily
    create(PREVIOUS)
    create(marker)
    monkeypatch.setattr(mod.os, "read", lambda *_: pytest.fail("marker must block before hashing"))
    result = mod.diagnose(NOW)
    assert result["failure"]["rejected_predicates"] == ["allowed_incomplete_marker_present"]


def test_bounded_directory_overflow_keeps_only_allowlisted_metadata(daily):
    _, create = daily
    create(TODAY)
    for number in range(17):
        create(f"PRIVATE-{number}")
    result = mod.diagnose(NOW)
    assert result["failure"]["phase"] == "directory_scan"
    assert result["failure"]["bounded_scan"]["entries_examined"] == 17
    assert "PRIVATE" not in json.dumps(result) and "selected" not in result


@pytest.mark.parametrize("stage", ["leaf_open", "leaf_hash"])
def test_errno_and_stage_without_raw_exception_and_no_fallback(daily, monkeypatch, stage):
    _, create = daily
    create(TODAY)
    create(PREVIOUS)
    original_open = mod.os.open
    if stage == "leaf_open":
        def open_file(name, *args, **kwargs):
            if name == TODAY:
                raise PermissionError(errno.EACCES, "PRIVATE-ERROR-PATH")
            return original_open(name, *args, **kwargs)
        monkeypatch.setattr(mod.os, "open", open_file)
    else:
        def read(*_):
            raise OSError(errno.EIO, "PRIVATE-ERROR-PAYLOAD")
        monkeypatch.setattr(mod.os, "read", read)
    result = mod.diagnose(NOW)
    assert result["failure"]["phase"] == stage
    assert result["failure"]["errno"] == (errno.EACCES if stage == "leaf_open" else errno.EIO)
    assert result["failure"]["errno_name"] in ("EACCES", "EIO")
    assert "PRIVATE" not in json.dumps(result) and "selected" not in result


@pytest.mark.parametrize("change", ["grow", "replace_leaf", "replace_directory", "create_today", "create_marker"])
def test_read_race_rejects_hash_and_cannot_reselect(daily, monkeypatch, change):
    directory, create = daily
    selected = create(PREVIOUS)
    original_read = mod.os.read
    changed = False

    def read(fd, limit):
        nonlocal changed
        data = original_read(fd, limit)
        if data and not changed:
            changed = True
            if change == "grow":
                with selected.open("ab") as stream:
                    stream.write(b"growth")
            elif change == "replace_leaf":
                selected.unlink()
                create(PREVIOUS)
            elif change == "replace_directory":
                directory.rename(directory.with_name(directory.name + "-renamed"))
                directory.mkdir()
                create(PREVIOUS)
            elif change == "create_today":
                create(TODAY)
            else:
                create(TODAY + ".partial")
        return data

    monkeypatch.setattr(mod.os, "read", read)
    result = mod.diagnose(NOW)
    assert changed and result["status"] == "partial_observation" and "selected" not in result


def test_absence_result_revalidates_live_directory(daily, monkeypatch):
    directory, _ = daily
    original_snapshot = mod.names_snapshot
    calls = 0

    def snapshot(*args):
        nonlocal calls
        result = original_snapshot(*args)
        calls += 1
        if calls == 1:
            directory.rename(directory.with_name(directory.name + "-renamed"))
            directory.mkdir()
        return result

    monkeypatch.setattr(mod, "names_snapshot", snapshot)
    result = mod.diagnose(NOW)
    assert "path_binding" not in result
    assert result["final_revalidation"]["phase"] == "parent_chain_recheck"


def test_current_stat_eacces_is_not_absence(daily, monkeypatch):
    _, create = daily
    create(PREVIOUS)
    original_stat = mod.os.stat

    def stat_file(name, *args, **kwargs):
        if name == TODAY:
            raise PermissionError(errno.EACCES, "PRIVATE")
        return original_stat(name, *args, **kwargs)

    monkeypatch.setattr(mod.os, "stat", stat_file)
    result = mod.diagnose(NOW)
    assert result["failure"]["phase"] == "leaf_stat" and result["failure"]["errno"] == errno.EACCES
    assert "selected" not in result


def test_old_reader_predicates_keep_age_separate(daily):
    _, create = daily
    create(PREVIOUS, age=27 * 3600)
    result = mod.diagnose(NOW)
    old = result["old_fixed_selection"]
    assert old["original_reader_rejected_predicates"] == []
    assert old["current_selection_rejected_predicates"] == ["mtime_older_than_26_hours"]
    assert old["no_payload_read_fd_open_verified"] is True


def test_root_parent_error_has_numeric_phase_and_component(monkeypatch):
    def fail(*_, **__):
        raise OSError(errno.EMFILE, "PRIVATE")
    monkeypatch.setattr(mod.os, "open", fail)
    result = mod.diagnose(NOW)
    assert result["failure"]["phase"] == "root_open"
    assert result["failure"]["component_index"] == 0
    assert result["failure"]["errno"] == errno.EMFILE
    assert "PRIVATE" not in json.dumps(result)


def test_leaf_predicates_report_all_reasons():
    info = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=1000, st_nlink=2,
                           st_size=mod.MAX_DUMP_BYTES + 1, st_mtime_ns=int(NOW.timestamp() * 10**9))
    assert mod.leaf_predicates(info, NOW) == ["not_regular", "leaf_uid_not_root",
        "leaf_group_or_other_writable", "leaf_link_count_not_one", "byte_limit_exceeded"]

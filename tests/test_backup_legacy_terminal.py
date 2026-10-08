"""Execute the retained legacy backup route with isolated synthetic adapters.

No Docker daemon, credentials or cloud backend is used. The opt-in native case
reuses the existing Unix-socket-only PG fixture for archive listing, not restore.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests import test_component_sql_contract_native as component_native

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "admin_service/backup.sh"
SENTINEL = "PRIVATE-BACKUP-ADAPTER-SENTINEL"
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux cron and directory flock")
real_pg = component_native.real_pg


def legacy_fixture(tmp_path, *, hour="00", rclone=True):
    """A closed PATH prevents accidental real Docker/rclone calls."""
    binaries = tmp_path / "bin"
    binaries.mkdir()
    backup = tmp_path / "backups"
    backup.mkdir(mode=0o700)
    for name in ("hourly", "daily"):
        (backup / name).mkdir(mode=0o700)
    payload = tmp_path / "synthetic.dump"
    payload.write_bytes(b"PGDMP-SYNTHETIC-ADAPTER-NOT-A-REAL-ARCHIVE")
    log = tmp_path / "calls.jsonl"
    commands = {
        "date": """import sys
values = {'+%Y%m%d-%H%M%S': '20261004-000001', '+%Y%m%d': '20261004',
          '+%H': HOUR, '+%F %T': '2026-10-04 00:00:01'}
print(values[sys.argv[1]])
""".replace("HOUR", repr(hour)),
        "docker": """import hashlib, json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['CALL_LOG'], 'a') as f: f.write(json.dumps(['docker', *args]) + '\\n')
if args == ['exec', 'supabase-db', 'pg_dump', '-U', 'postgres', '-Fc', '-d', 'postgres']:
    sys.stdout.buffer.write(Path(os.environ['FIXTURE_DUMP']).read_bytes())
    if os.environ.get('FAIL_DUMP'):
        sys.stderr.write('PRIVATE-BACKUP-ADAPTER-SENTINEL'); sys.exit(7)
elif args == ['exec', '-i', 'supabase-db', 'pg_restore', '--list']:
    data = sys.stdin.buffer.read()
    assert not list((Path(os.environ['COSTFLOW_BACKUP_DIR']) / 'hourly').glob('costflow-20261004*.dump'))
    if os.environ.get('NATIVE_PG_RESTORE'):
        result = subprocess.run([os.environ['NATIVE_PG_RESTORE'], '--list'], input=data,
                                capture_output=True, timeout=10)
        with open(os.environ['CALL_LOG'], 'a') as f:
            f.write(json.dumps(['native_pg_restore_list', result.returncode,
                                len(data), hashlib.sha256(data).hexdigest()]) + '\\n')
        sys.stdout.buffer.write(result.stdout); sys.stderr.buffer.write(result.stderr)
        sys.exit(result.returncode)
    if os.environ.get('FAIL_LIST'):
        sys.stderr.write('PRIVATE-BACKUP-ADAPTER-SENTINEL'); sys.exit(1)
else:
    raise AssertionError('unexpected_docker_operation')
""",
        "find": """import json, os, subprocess, sys
with open(os.environ['CALL_LOG'], 'a') as f: f.write(json.dumps(['find', *sys.argv[1:]]) + '\\n')
if os.environ.get('FAIL_ROTATION'):
    sys.stderr.write('PRIVATE-BACKUP-ADAPTER-SENTINEL'); sys.exit(1)
sys.exit(subprocess.run([REAL_FIND, *sys.argv[1:]], check=False).returncode)
""".replace("REAL_FIND", repr(shutil.which("find"))),
    }
    if rclone:
        commands["rclone"] = """import json, os, sys
from pathlib import Path
with open(os.environ['CALL_LOG'], 'a') as f: f.write(json.dumps(['rclone', *sys.argv[1:]]) + '\\n')
assert 'copy' in sys.argv and not any(x in sys.argv for x in ('sync', 'delete', 'purge'))
if os.environ.get('FAIL_COPY'):
    sys.stderr.write('PRIVATE-BACKUP-ADAPTER-SENTINEL'); sys.exit(1)
source = Path(sys.argv[sys.argv.index('copy')+1])
assert source == Path(os.environ['COSTFLOW_BACKUP_DIR']) / 'daily'
assert source.is_dir()
"""
    for name, body in commands.items():
        path = binaries / name
        path.write_text(f"#!{sys.executable}\n" + body)
        path.chmod(0o700)
    for name in ("mkdir", "mv", "cat", "flock", "cp", "du", "cut"):
        (binaries / name).symlink_to(shutil.which(name))
    environment = {"PATH": str(binaries), "LANG": "C", "COSTFLOW_BACKUP_DIR": str(backup),
                   "CALL_LOG": str(log), "FIXTURE_DUMP": str(payload)}
    return environment, backup, log, payload


def run_legacy(environment, *, script=SCRIPT):
    return subprocess.run(["/usr/bin/bash", str(script)], env=environment,
                          capture_output=True, text=True, timeout=15)


def calls(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def expired_files(backup):
    result = []
    for name in ("hourly", "daily"):
        path = backup / name / "costflow-20260101.dump"
        path.write_bytes(b"PRESERVE-UNTIL-COPY-COMPLETES")
        age = time.time() - 100 * 86400
        os.utime(path, (age, age))
        result.append(path)
    return result


def test_copy_failure_is_nonzero_preserves_local_and_expired_archives(tmp_path):
    environment, backup, log, payload = legacy_fixture(tmp_path)
    old = expired_files(backup)
    environment["FAIL_COPY"] = "1"
    result = run_legacy(environment)
    assert result.returncode == 5
    assert result.stderr.strip() == "backup_daily_copy_failed" and result.stdout == ""
    assert all(path.read_bytes() == b"PRESERVE-UNTIL-COPY-COMPLETES" for path in old)
    assert (backup / "hourly/costflow-20261004-000001.dump").read_bytes() == payload.read_bytes()
    assert (backup / "daily/costflow-20261004.dump").read_bytes() == payload.read_bytes()
    assert not any(row[0] == "find" for row in calls(log))


def test_missing_copy_tool_is_nonzero_after_preserving_local_export(tmp_path):
    environment, backup, log, payload = legacy_fixture(tmp_path, rclone=False)
    old = expired_files(backup)
    result = run_legacy(environment)
    assert result.returncode == 5 and result.stderr.strip() == "backup_daily_copy_tool_missing"
    assert result.stdout == "" and all(path.exists() for path in old)
    assert (backup / "hourly/costflow-20261004-000001.dump").read_bytes() == payload.read_bytes()
    assert not any(row[0] in {"rclone", "find"} for row in calls(log))


@pytest.mark.parametrize("failure,code,status", [
    ("FAIL_DUMP", "backup_dump_failed", 3),
    ("FAIL_LIST", "backup_archive_listing_failed", 4),
])
def test_invalid_exports_never_publish_copy_or_rotate(tmp_path, failure, code, status):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    old = expired_files(backup)
    environment[failure] = "1"
    result = run_legacy(environment)
    assert result.returncode == status and result.stderr.strip() == code and result.stdout == ""
    assert not (backup / "hourly/costflow-20261004-000001.dump").exists()
    assert (backup / "hourly/costflow-20261004-000001.dump.tmp").exists()
    assert not (backup / "daily/costflow-20261004.dump").exists()
    assert all(path.exists() for path in old)
    assert not any(row[0] in {"rclone", "find"} for row in calls(log))


def test_empty_export_is_not_listed_or_published(tmp_path):
    environment, backup, log, payload = legacy_fixture(tmp_path)
    payload.write_bytes(b"")
    result = run_legacy(environment)
    assert result.returncode == 4 and result.stderr.strip() == "backup_archive_listing_failed"
    assert len(calls(log)) == 1 and not list((backup / "hourly").glob("*.dump"))


def test_success_copies_before_real_local_rotation_with_private_new_files(tmp_path):
    environment, backup, log, payload = legacy_fixture(tmp_path)
    old = expired_files(backup)
    result = run_legacy(environment)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "legacy_backup_completed: postgres_archive_listed daily_copy_command_succeeded",
        "complete_recovery_qualified=false offhost_readback_verified=false",
    ]
    stages = [row[0] for row in calls(log)]
    assert stages == ["docker", "docker", "rclone", "find", "find"]
    assert not any(path.exists() for path in old)
    for path in backup.glob("*/*.dump"):
        assert path.read_bytes() == payload.read_bytes() and path.stat().st_mode & 0o777 == 0o600
    assert not list(backup.glob("*/*.tmp"))


def test_rotation_failure_has_no_success_terminal(tmp_path):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    old = expired_files(backup)
    environment["FAIL_ROTATION"] = "1"
    result = run_legacy(environment)
    assert result.returncode == 6 and result.stderr.strip() == "backup_local_rotation_failed"
    assert result.stdout == "" and all(path.exists() for path in old)
    assert [row[0] for row in calls(log)][-2:] == ["rclone", "find"]


@pytest.mark.parametrize("suffix,code,status", [
    ("", "backup_hourly_output_exists", 2),
    (".tmp", "backup_hourly_partial_exists", 2),
])
def test_hourly_collisions_are_preserved_before_dump(tmp_path, suffix, code, status):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    path = backup / ("hourly/costflow-20261004-000001.dump" + suffix)
    path.write_bytes(b"PRESERVE-EXISTING")
    result = run_legacy(environment)
    assert result.returncode == status and result.stderr.strip() == code
    assert result.stdout == "" and path.read_bytes() == b"PRESERVE-EXISTING" and not calls(log)


def test_existing_daily_archive_is_preserved(tmp_path):
    environment, backup, _log, _payload = legacy_fixture(tmp_path)
    daily = backup / "daily/costflow-20261004.dump"
    daily.write_bytes(b"FIRST-DAILY-ARCHIVE")
    result = run_legacy(environment)
    assert result.returncode == 0 and daily.read_bytes() == b"FIRST-DAILY-ARCHIVE"


@pytest.mark.parametrize("kind", ["empty", "directory", "symlink"])
def test_invalid_existing_daily_is_preserved_without_copy_or_rotation(tmp_path, kind):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    daily = backup / "daily/costflow-20261004.dump"
    if kind == "empty":
        daily.touch()
    elif kind == "directory":
        daily.mkdir()
    else:
        daily.symlink_to(tmp_path / "unresolved-owner-file")
    result = run_legacy(environment)
    code = "backup_daily_output_symlink_forbidden" if kind == "symlink" else "backup_existing_daily_invalid"
    assert result.returncode == 2 and result.stderr.strip() == code
    assert daily.exists() or daily.is_symlink()
    assert not any(row[0] in {"rclone", "find"} for row in calls(log))


def test_failed_daily_publication_keeps_partial_and_hourly_without_copy(tmp_path):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    partial = backup / "daily/costflow-20261004.dump.tmp"
    partial.write_bytes(b"PRESERVE-PREVIOUS-PARTIAL")
    result = run_legacy(environment)
    assert result.returncode == 2 and result.stderr.strip() == "backup_daily_partial_exists"
    assert partial.read_bytes() == b"PRESERVE-PREVIOUS-PARTIAL"
    assert (backup / "hourly/costflow-20261004-000001.dump").exists()
    assert not any(row[0] in {"rclone", "find"} for row in calls(log))


@pytest.mark.parametrize("scope", ["hourly", "daily"])
@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory"])
def test_nonregular_partial_paths_are_preserved_without_opening(tmp_path, scope, kind):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    name = "costflow-20261004-000001.dump.tmp" if scope == "hourly" else "costflow-20261004.dump.tmp"
    partial = backup / scope / name
    if kind == "symlink":
        partial.symlink_to("/dev/null")
    elif kind == "fifo":
        os.mkfifo(partial, 0o600)
    else:
        partial.mkdir()
    before = partial.lstat()
    result = run_legacy(environment)
    assert result.returncode == 2 and result.stderr.strip() == f"backup_{scope}_partial_exists"
    after = partial.lstat()
    assert (after.st_dev, after.st_ino, after.st_mode, after.st_size, after.st_mtime_ns,
            after.st_ctime_ns) == (before.st_dev, before.st_ino, before.st_mode,
                                  before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    recorded = calls(log)
    assert not any(row[0] in {"rclone", "find"} for row in recorded)
    if scope == "hourly":
        assert not recorded
    else:
        assert [row[0] for row in recorded] == ["docker", "docker"]
        assert (backup / "hourly/costflow-20261004-000001.dump").exists()


@pytest.mark.parametrize("scope", ["hourly", "daily"])
@pytest.mark.parametrize("kind", ["file", "directory"])
def test_publication_races_preserve_final_and_partial_without_copy(tmp_path, scope, kind):
    environment, backup, log, payload = legacy_fixture(tmp_path)
    environment.update(RACE_SCOPE=scope, RACE_KIND=kind)
    mv = tmp_path / "bin/mv"
    mv.unlink()
    mv.write_text(f"#!{sys.executable}\n" + """import os, subprocess, sys
from pathlib import Path
destination = Path(sys.argv[-1])
if destination.parent.name == os.environ['RACE_SCOPE']:
    if os.environ['RACE_KIND'] == 'file':
        destination.write_bytes(b'PRESERVE-RACED-FINAL')
    else:
        destination.mkdir()
sys.exit(subprocess.run([REAL_MV, *sys.argv[1:]], check=False).returncode)
""".replace("REAL_MV", repr(shutil.which("mv"))))
    mv.chmod(0o700)
    result = run_legacy(environment)
    assert result.returncode == 3 and result.stderr.strip() == f"backup_{scope}_publication_failed"
    name = "costflow-20261004-000001.dump" if scope == "hourly" else "costflow-20261004.dump"
    final = backup / scope / name
    if kind == "file":
        assert final.read_bytes() == b"PRESERVE-RACED-FINAL"
    else:
        assert final.is_dir() and not list(final.iterdir())
    assert final.with_name(final.name + ".tmp").read_bytes() == payload.read_bytes()
    assert not any(row[0] in {"rclone", "find"} for row in calls(log))


def test_directory_lock_rejects_concurrent_dump_without_commands(tmp_path):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    import fcntl
    descriptor = os.open(backup, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = run_legacy(environment)
    finally:
        os.close(descriptor)
    assert result.returncode == 2 and result.stderr.strip() == "backup_already_running"
    assert not calls(log) and not list(backup.glob("*/*.dump*"))


@pytest.mark.parametrize("kind,code", [
    ("missing", "backup_lock_tool_missing"),
    ("failed", "backup_directory_lock_failed"),
])
def test_unusable_lock_fails_before_dump(tmp_path, kind, code):
    environment, _backup, log, _payload = legacy_fixture(tmp_path)
    tool = tmp_path / "bin/flock"
    tool.unlink()
    if kind == "failed":
        tool.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(64)\n")
        tool.chmod(0o700)
    result = run_legacy(environment)
    assert result.returncode == 2 and result.stderr.strip() == code and not calls(log)


def test_daytime_export_does_not_manufacture_current_daily(tmp_path):
    environment, backup, _log, _payload = legacy_fixture(tmp_path, hour="12")
    result = run_legacy(environment)
    assert result.returncode == 0 and not list((backup / "daily").iterdir())
    assert "offhost_readback_verified=false" in result.stdout


@pytest.mark.parametrize("directory", ["backups", "hourly", "daily"])
def test_symlink_directories_fail_before_commands(tmp_path, directory):
    environment, backup, log, _payload = legacy_fixture(tmp_path)
    target = backup if directory == "backups" else backup / directory
    renamed = target.with_name(target.name + "-preserve")
    target.rename(renamed)
    target.symlink_to(renamed, target_is_directory=True)
    result = run_legacy(environment)
    assert result.returncode == 2 and result.stderr.strip() == "backup_directory_symlink_forbidden"
    assert not calls(log)


def test_selected_existing_config_is_passed_without_exposing_values(tmp_path):
    environment, _backup, log, _payload = legacy_fixture(tmp_path)
    environment["COSTFLOW_RCLONE_CONFIG"] = str(tmp_path / SENTINEL)
    result = run_legacy(environment)
    assert result.returncode == 0 and SENTINEL not in result.stdout + result.stderr
    command = next(row for row in calls(log) if row[0] == "rclone")
    assert command[1:3] == ["--config", environment["COSTFLOW_RCLONE_CONFIG"]]


def test_native_archive_listing_accepts_real_dump_and_rejects_damaged_header(real_pg, tmp_path):
    """Only a new tiny Unix-socket fixture and actual local clients; no native OCI claim."""
    cluster, _root, evidence = real_pg
    with cluster("bk") as client:
        seeded = client("psql", ["-U", "supabase_admin", "-d", "postgres", "-X", "--set=ON_ERROR_STOP=1"],
                        input=b"CREATE TABLE backup_terminal_fixture(id integer PRIMARY KEY);\nINSERT INTO backup_terminal_fixture VALUES (1),(2);\n",
                        capture_output=True)
        assert seeded.returncode == 0
        exported = client("pg_dump", ["-U", "supabase_admin", "-d", "postgres", "-Fc"], capture_output=True)
        assert exported.returncode == 0 and exported.stdout.startswith(b"PGDMP")
        check = {"database_rows": 2, "dump_bytes": len(exported.stdout),
                 "dump_sha256": hashlib.sha256(exported.stdout).hexdigest(),
                 "actual_pg_restore_binary": str(Path(os.environ["COSTFLOW_TEST_PG_BIN"]) / "pg_restore"),
                 "oci_or_production_restore_qualified": False}
        for damaged in (False, True):
            directory = tmp_path / ("damaged" if damaged else "valid")
            directory.mkdir()
            environment, backup, log, payload = legacy_fixture(directory)
            payload.write_bytes(b"PGDMP" + bytes(24) if damaged else exported.stdout)
            environment["NATIVE_PG_RESTORE"] = check["actual_pg_restore_binary"]
            result = run_legacy(environment)
            assert result.returncode == (4 if damaged else 0)
            observed = next(row for row in calls(log) if row[0] == "native_pg_restore_list")
            assert observed[1] == (1 if damaged else 0)
            check["damaged" if damaged else "valid"] = {"backup_exit": result.returncode,
                "native_listing_exit": observed[1], "input_bytes": observed[2], "input_sha256": observed[3]}
            if damaged:
                assert not list((backup / "hourly").glob("*.dump"))
                assert not any(row[0] in {"rclone", "find"} for row in calls(log))
        evidence["checks"]["backup_terminal_native_archive_listing"] = check

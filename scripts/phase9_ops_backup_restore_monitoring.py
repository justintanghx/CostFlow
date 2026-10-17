"""Collect Phase 9 backup, restore, monitoring and alerting evidence.

Default mode is read-only. `--run-restore-drill` creates a temporary restore
database from the latest backup, verifies that tables exist, and drops the
temporary database after the drill.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from phase9_final_data_invariants import DEFAULT_ARTIFACT_DIR  # noqa: E402
from phase9_postgres_prepare import (  # noqa: E402
    BACKUP_DAILY_DIR,
    BACKUP_HOURLY_DIR,
    BACKUP_SCRIPT_PATH,
    _docker_cmd,
    _latest_backup_command,
    _ssh_base,
)
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402
from staging_restore_binding import (  # noqa: E402
    StagingBindingError,
    _recovery_json,
    validate_recovery_coverage,
)

HEALTH_MONITOR_PATH = "/opt/costflow/health-monitor.sh"
HEALTH_MONITOR_CRON_PATH = "/etc/cron.d/costflow-monitor"
HEALTH_MONITOR_LOG_PATH = "/opt/costflow/health-monitor.log"
HEALTH_ALERT_LOG_PATH = "/opt/costflow/alerts.log"
HEALTH_STATUS_PATH = "/opt/costflow/health-status.json"


def _remote(values: dict[str, str], command: str, *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_ssh_base(values), command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _remote_text(values: dict[str, str], command: str, *, timeout: int = 60) -> str:
    completed = _remote(values, command, timeout=timeout)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or command).strip())
    return (completed.stdout or "").strip()


def _server_dir(values: dict[str, str]) -> str:
    value = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not value:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    return value


def _compose_file(values: dict[str, str]) -> str:
    return (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()


def _psql(values: dict[str, str], sql: str, *, database: str = "postgres", timeout: int = 60) -> str:
    server_dir = _server_dir(values)
    compose_file = _compose_file(values)
    command = (
        f"cd {shlex.quote(server_dir)} && "
        f"printf %s {shlex.quote(sql)} | "
        + _docker_cmd(
            "compose -f "
            f"{shlex.quote(compose_file)} exec -T db "
            f"psql -U postgres -d {shlex.quote(database)} -Atq"
        )
    )
    return _remote_text(values, command, timeout=timeout)


def _latest_backup(values: dict[str, str]) -> dict[str, str]:
    hourly = _remote_text(
        values,
        _latest_backup_command(BACKUP_HOURLY_DIR),
    )
    daily = _remote_text(
        values,
        _latest_backup_command(BACKUP_DAILY_DIR),
    )
    chosen = daily or hourly
    return {"hourly": hourly, "daily": daily, "chosen_for_restore": chosen}


def inspect_backup_schedule(values: dict[str, str]) -> dict[str, Any]:
    script_present = _remote(values, f"test -x {shlex.quote(BACKUP_SCRIPT_PATH)}").returncode == 0
    cron = _remote_text(
        values,
        " && ".join(
            [
                "true",
                "(test -f /etc/cron.d/costflow-backup && cat /etc/cron.d/costflow-backup || true)",
                "(crontab -l 2>/dev/null | grep -i costflow || true)",
            ]
        ),
    )
    backups = _latest_backup(values)
    return {
        "script_path": BACKUP_SCRIPT_PATH,
        "script_present": script_present,
        "cron_present": bool(cron.strip()),
        "cron_excerpt": cron.strip()[:1000],
        "latest_backup": backups,
        "configured": script_present and bool(cron.strip()) and bool(backups["chosen_for_restore"]),
    }


def _heredoc(path: str, content: str) -> str:
    marker = "PHASE9_EOF"
    while marker in content:
        marker += "_X"
    return f"cat > {shlex.quote(path)} <<'{marker}'\n{content.rstrip()}\n{marker}\n"


def install_basic_monitoring(values: dict[str, str]) -> dict[str, Any]:
    server_dir = _server_dir(values)
    compose_file = _compose_file(values)
    monitor_script = f"""#!/usr/bin/env bash
set -u
SERVER_DIR={shlex.quote(server_dir)}
COMPOSE_FILE={shlex.quote(compose_file)}
LOG={shlex.quote(HEALTH_MONITOR_LOG_PATH)}
ALERT_LOG={shlex.quote(HEALTH_ALERT_LOG_PATH)}
STATUS={shlex.quote(HEALTH_STATUS_PATH)}
TS=$(date -Is)
business_status=fail
postgres_status=fail

docker_compose() {{
  docker compose -f "$COMPOSE_FILE" "$@" 2>/dev/null || sudo -n docker compose -f "$COMPOSE_FILE" "$@"
}}

if curl -fsS --max-time 10 http://127.0.0.1:8000/business-api/health >/dev/null 2>&1; then
  business_status=pass
fi

if cd "$SERVER_DIR" && docker_compose exec -T db pg_isready -U postgres -d postgres >/dev/null 2>&1; then
  postgres_status=pass
fi

cat > "$STATUS" <<JSON
{{"generated_at":"$TS","business_api":"$business_status","postgres":"$postgres_status"}}
JSON
echo "$TS business_api=$business_status postgres=$postgres_status" >> "$LOG"

if [ "$business_status" != "pass" ] || [ "$postgres_status" != "pass" ]; then
  message="ALERT CostFlow health check failed business_api=$business_status postgres=$postgres_status"
  echo "$TS $message" >> "$ALERT_LOG"
  logger -t costflow-monitor "$message" || true
  exit 2
fi
"""
    cron_content = f"""SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
*/5 * * * * root {HEALTH_MONITOR_PATH} >> /opt/costflow/health-monitor.cron.log 2>&1
"""
    remote_script = "\n".join(
        [
            "set -e",
            "sudo -n mkdir -p /opt/costflow",
            _heredoc("/tmp/costflow-health-monitor.sh", monitor_script),
            _heredoc("/tmp/costflow-monitor.cron", cron_content),
            f"sudo -n install -m 0755 /tmp/costflow-health-monitor.sh {shlex.quote(HEALTH_MONITOR_PATH)}",
            f"sudo -n install -m 0644 /tmp/costflow-monitor.cron {shlex.quote(HEALTH_MONITOR_CRON_PATH)}",
            f"sudo -n touch {shlex.quote(HEALTH_MONITOR_LOG_PATH)} {shlex.quote(HEALTH_ALERT_LOG_PATH)}",
            f"sudo -n chmod 0644 {shlex.quote(HEALTH_MONITOR_LOG_PATH)} {shlex.quote(HEALTH_ALERT_LOG_PATH)}",
            f"sudo -n {shlex.quote(HEALTH_MONITOR_PATH)}",
        ]
    )
    completed = _remote(values, remote_script, timeout=120)
    return {
        "script_path": HEALTH_MONITOR_PATH,
        "cron_path": HEALTH_MONITOR_CRON_PATH,
        "log_path": HEALTH_MONITOR_LOG_PATH,
        "alert_log_path": HEALTH_ALERT_LOG_PATH,
        "status_path": HEALTH_STATUS_PATH,
        "returncode": completed.returncode,
        "stdout": (completed.stdout or "").strip()[:2000],
        "stderr": (completed.stderr or "").strip()[:2000],
        "installed": completed.returncode == 0,
    }


def inspect_monitoring(values: dict[str, str]) -> dict[str, Any]:
    candidates = _remote_text(
        values,
        " ; ".join(
            (
                "ls -1 /etc/cron.d/costflow-monitor /etc/cron.d/costflow-health 2>/dev/null || true",
                "systemctl list-timers --all --no-pager 2>/dev/null | grep -i costflow || true",
                "grep -R \"business-api\\|postgres\\|costflow\" /etc/cron.d /etc/systemd/system /opt/costflow 2>/dev/null | head -n 60 || true",
            )
        ),
    )
    has_business_api = bool(re.search(r"business-api|business_api|/business-api|costflow-business-api", candidates, re.I))
    has_postgres = bool(re.search(r"postgres|pg_isready|5432|supabase-db", candidates, re.I))
    return {
        "raw_evidence": candidates.strip()[:4000],
        "business_api_health_monitor": has_business_api,
        "postgres_health_monitor": has_postgres,
    }


def inspect_alerting(values: dict[str, str]) -> dict[str, Any]:
    evidence = _remote_text(
        values,
        " || ".join(
            [
                "grep -R \"webhook\\|mail\\|alert\\|smtp\" /etc/cron.d/costflow* /opt/costflow 2>/dev/null | head -n 30",
                "true",
            ]
        ),
    )
    configured = bool(re.search(r"webhook|mail|alert|smtp", evidence, re.I))
    return {"configured": configured, "raw_evidence": evidence.strip()[:4000]}


def inspect_audit_retention(values: dict[str, str]) -> dict[str, Any]:
    value = ""
    try:
        value = _psql(
            values,
            "select current_setting('costflow.audit_retention_days', true);",
            timeout=60,
        ).strip()
    except RuntimeError:
        value = ""
    env_value = _remote_text(
        values,
        f"cd {shlex.quote(_server_dir(values))} && grep -E 'BUSINESS_API_.*RETENTION|AUDIT_.*RETENTION' .env 2>/dev/null || true",
    )
    days = 0
    for candidate in (value, env_value):
        match = re.search(r"(\d+)", candidate or "")
        if match:
            days = max(days, int(match.group(1)))
    return {"days": days, "configured_180_days": days >= 180, "raw_evidence": env_value.strip()[:2000]}


def run_restore_drill(values: dict[str, str], *, timestamp: str) -> dict[str, Any]:
    backups = _latest_backup(values)
    backup = backups["chosen_for_restore"]
    if not backup:
        return {"passed": False, "reason": "no backup dump found", "latest_backup": backups}
    if backup.endswith(".dump.zst"):
        read_backup = f"zstd -q -dc --long=27 -- {shlex.quote(backup)}"
    elif backup.endswith(".dump"):
        read_backup = f"cat -- {shlex.quote(backup)}"
    else:
        raise ValueError("unsupported complete backup format")
    safe_timestamp = re.sub(r"[^A-Za-z0-9_]", "_", timestamp)
    drill_db = f"cf_restore_{hashlib.sha1(safe_timestamp.encode('utf-8')).hexdigest()[:12]}"
    server_dir = _server_dir(values)
    compose_file = _compose_file(values)
    create_sql = (
        f"drop database if exists {drill_db} with (force);\n"
        f"create database {drill_db};\n"
    )
    drop_sql = f"drop database if exists {drill_db} with (force);\n"
    restore_command = (
        f"cd {shlex.quote(server_dir)} && "
        f"printf %s {shlex.quote(create_sql)} | "
        + _docker_cmd(
            f"compose -f {shlex.quote(compose_file)} exec -T db psql -U postgres -d postgres -v ON_ERROR_STOP=1 -q"
        )
        + " && "
        f"{read_backup} | "
        + _docker_cmd(
            f"compose -f {shlex.quote(compose_file)} exec -T db "
            f"pg_restore -U postgres -d {shlex.quote(drill_db)} --schema=public --no-owner --no-privileges"
        )
    )
    completed = _remote(values, "bash -o pipefail -c " + shlex.quote(restore_command), timeout=600)
    table_count = ""
    drop_status = "not_attempted"
    try:
        if completed.returncode == 0:
            table_count = _psql(
                values,
                "select count(*) from pg_class where relkind = 'r';",
                database=drill_db,
                timeout=120,
            ).strip()
    finally:
        drop_completed = _remote(
            values,
            f"cd {shlex.quote(server_dir)} && printf %s {shlex.quote(drop_sql)} | "
            + _docker_cmd(
                f"compose -f {shlex.quote(compose_file)} exec -T db psql -U postgres -d postgres -q"
            ),
            timeout=120,
        )
        drop_status = "pass" if drop_completed.returncode == 0 else "fail"
    passed = completed.returncode == 0 and table_count.isdigit() and int(table_count) > 0 and drop_status == "pass"
    return {
        "passed": passed,
        "database": drill_db,
        "backup": backup,
        "table_count": int(table_count) if table_count.isdigit() else 0,
        "restore_returncode": completed.returncode,
        "restore_error": (completed.stderr or completed.stdout or "").strip()[:4000],
        "drop_status": drop_status,
    }


def build_report(
    *,
    env_file: Path,
    timestamp: str,
    run_restore: bool = False,
    install_monitoring: bool = False,
) -> dict[str, Any]:
    values = _parse_env(env_file)
    install_result = install_basic_monitoring(values) if install_monitoring else None
    backup = inspect_backup_schedule(values)
    monitoring = inspect_monitoring(values)
    alerting = inspect_alerting(values)
    retention = inspect_audit_retention(values)
    restore = (
        run_restore_drill(values, timestamp=timestamp)
        if run_restore
        else {"passed": False, "reason": "restore drill not requested"}
    )
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "restore-drill" if run_restore else "inspect",
        "backup_schedule_configured": backup["configured"],
        "restore_drill_passed": restore["passed"],
        "business_api_health_monitor": monitoring["business_api_health_monitor"],
        "postgres_health_monitor": monitoring["postgres_health_monitor"],
        "alerting_configured": alerting["configured"],
        "audit_retention_180_days": retention["configured_180_days"],
        "evidence": {
            "backup": backup,
            "restore_drill": restore,
            "monitoring": monitoring,
            "alerting": alerting,
            "audit_retention": retention,
        },
    }
    if install_result is not None:
        report["evidence"]["monitoring_install"] = install_result
    report["ready"] = all(
        report[key] is True
        for key in (
            "backup_schedule_configured",
            "restore_drill_passed",
            "business_api_health_monitor",
            "postgres_health_monitor",
            "alerting_configured",
            "audit_retention_180_days",
        )
    )
    return report


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--timestamp", default="")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--run-restore-drill", action="store_true")
    parser.add_argument("--install-basic-monitoring", action="store_true")
    parser.add_argument("--recovery-coverage-manifest", type=Path)
    parser.add_argument("--expected-recovery-coverage-sha256", default="")
    parser.add_argument("--expected-source-fingerprint-sha256", default="")
    parser.add_argument("--expected-dump-sha256", default="")
    parser.add_argument("--expected-canonical-snapshot-sha256", default="")
    parser.add_argument(
        "--expected-service-image-id", action="append", metavar="SERVICE=sha256:ID",
        help="Offline coverage only: repeat for all ten services using independently reviewed image IDs",
    )
    parser.add_argument(
        "--expected-compose-chain", metavar="JSON",
        help="Offline coverage only: independently reviewed ordered list of path/bytes/sha256 descriptors",
    )
    args = parser.parse_args(argv)

    if args.recovery_coverage_manifest is not None:
        if args.run_restore_drill or args.install_basic_monitoring:
            print("recovery_offline_validation_cannot_request_remote_operations")
            return 2
        try:
            expected_compose = None
            if args.expected_compose_chain is not None:
                try:
                    raw = args.expected_compose_chain.encode("utf-8")
                    if len(raw) > 1024 * 1024:
                        raise ValueError
                    expected_compose = _recovery_json(raw)
                    if type(expected_compose) is not list:
                        raise ValueError
                except (ValueError, RecursionError) as exc:
                    raise StagingBindingError("recovery_compose_chain_binding") from exc
            expected_images = None
            if args.expected_service_image_id is not None:
                expected_images = {}
                for binding in args.expected_service_image_id:
                    name, separator, image_id = binding.partition("=")
                    if not separator or name in expected_images:
                        raise StagingBindingError("recovery_service_image_binding")
                    expected_images[name] = image_id
            report = validate_recovery_coverage(
                args.recovery_coverage_manifest,
                expected_sha256=args.expected_recovery_coverage_sha256,
                source_fingerprint_sha256=args.expected_source_fingerprint_sha256,
                dump_sha256=args.expected_dump_sha256,
                canonical_snapshot_sha256=args.expected_canonical_snapshot_sha256,
                expected_service_image_ids=expected_images,
                expected_compose_chain=expected_compose,
            )
        except StagingBindingError as exc:
            print(str(exc))
            return 2
        print(json.dumps(report, sort_keys=True))
        return 0
    if any(
        (
            args.expected_recovery_coverage_sha256,
            args.expected_source_fingerprint_sha256,
            args.expected_dump_sha256,
            args.expected_canonical_snapshot_sha256,
            args.expected_service_image_id,
            args.expected_compose_chain is not None,
        )
    ):
        print("recovery_coverage_manifest_required")
        return 2

    timestamp = args.timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report = build_report(
        env_file=args.env_file,
        timestamp=timestamp,
        run_restore=args.run_restore_drill,
        install_monitoring=args.install_basic_monitoring,
    )
    output = args.json_out or (DEFAULT_ARTIFACT_DIR / f"phase9_ops_backup_restore_monitoring_{timestamp}.json")
    _write_report(output, report)
    print(output)
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

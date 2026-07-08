"""Read-only remote preflight for the Phase 9 cloud cutover workflow."""

from __future__ import annotations

import argparse
import json
import shlex
import ssl
import subprocess
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env


@dataclass
class CheckResult:
    name: str
    status: str
    detail: str
    blocking: bool = False


def _result(name: str, status: str, detail: str, *, blocking: bool = False) -> CheckResult:
    return CheckResult(name=name, status=status, detail=detail, blocking=blocking)


def _ssh_base(values: dict[str, str]) -> list[str] | None:
    host = (values.get("PHASE9_SSH_HOST") or "").strip()
    user = (values.get("PHASE9_SSH_USER") or "").strip()
    key_path = (values.get("PHASE9_SSH_KEY_PATH") or "").strip()
    port = (values.get("PHASE9_SSH_PORT") or "22").strip() or "22"
    if not host or not user or not key_path:
        return None
    key_file = Path(key_path).expanduser()
    if not key_file.is_file():
        return None
    return [
        "ssh",
        "-i",
        str(key_file),
        "-p",
        port,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=8",
        f"{user}@{host}",
    ]


def _run_ssh(values: dict[str, str], remote_cmd: str, name: str, *, timeout: int = 20) -> CheckResult:
    base = _ssh_base(values)
    if base is None:
        return _result(name, "fail", "SSH host/user/key path is incomplete", blocking=True)
    try:
        completed = subprocess.run(
            [*base, remote_cmd],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return _result(name, "fail", "SSH command timed out", blocking=True)
    if completed.returncode == 0:
        return _result(name, "pass", "remote command succeeded")
    detail = (completed.stderr or completed.stdout or "").strip().splitlines()
    message = detail[-1] if detail else f"ssh exited with {completed.returncode}"
    return _result(name, "fail", message, blocking=True)


def _run_ssh_capture(
    values: dict[str, str],
    remote_cmd: str,
    name: str,
    *,
    timeout: int = 20,
    blocking: bool = False,
    success_detail: str | None = None,
    failure_detail: str | None = None,
) -> tuple[CheckResult, str]:
    base = _ssh_base(values)
    if base is None:
        return (
            _result(name, "fail", "SSH host/user/key path is incomplete", blocking=True),
            "",
        )
    try:
        completed = subprocess.run(
            [*base, remote_cmd],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return (_result(name, "fail", "SSH command timed out", blocking=True), "")
    output = (completed.stdout or completed.stderr or "").strip()
    if completed.returncode == 0:
        detail = success_detail or _compact_output(output) or "remote command succeeded"
        return (_result(name, "pass", detail, blocking=blocking), output)
    detail = failure_detail or _compact_output(output) or f"ssh exited with {completed.returncode}"
    return (_result(name, "fail", detail, blocking=blocking), output)


def _compact_output(output: str, *, limit: int = 240) -> str:
    text = " ; ".join(part.strip() for part in output.splitlines() if part.strip())
    return text[:limit]


def _docker_cmd(cmd: str) -> str:
    """Run docker as the login user when possible, otherwise fall back to sudo -n."""
    return f"(docker {cmd} 2>/dev/null || sudo -n docker {cmd})"


def _compose_psql_cmd(compose_file: str, sql: str) -> str:
    quoted_compose = shlex.quote(compose_file)
    quoted_sql = sql.replace('"', '\\"')
    return _docker_cmd(
        f'compose -f {quoted_compose} exec -T db psql -U postgres -d postgres -Atqc "{quoted_sql}"'
    )


def _http_probe(url: str, name: str, *, expect: set[int], blocking: bool) -> CheckResult:
    context = ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(url, context=context, timeout=10) as response:
            status = int(getattr(response, "status", 200))
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
    except Exception as exc:
        return _result(name, "fail", f"request failed: {exc}", blocking=blocking)
    if status in expect:
        return _result(name, "pass", f"HTTP {status}")
    return _result(name, "warn", f"HTTP {status}", blocking=False)


def build_report(env_path: Path) -> dict[str, Any]:
    values = _parse_env(env_path)
    checks: list[CheckResult] = []
    checks.append(
        _result(
            "env:file",
            "pass" if env_path.exists() else "fail",
            "env file exists" if env_path.exists() else "env file is missing",
            blocking=not env_path.exists(),
        )
    )

    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip()
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    kong_yml = (values.get("PHASE9_KONG_YML_PATH") or "").strip()
    supabase_url = (values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")

    checks.append(_run_ssh(values, "echo phase9-ssh-ok", "ssh:connectivity"))
    if server_dir:
        quoted_dir = shlex.quote(server_dir)
        checks.append(
            _run_ssh(
                values,
                f"test -d {quoted_dir}",
                "ssh:server_dir",
            )
        )
        checks.append(
            _run_ssh(
                values,
                f"test -f {quoted_dir}/{shlex.quote(compose_file)}",
                "ssh:compose_file",
            )
        )
        checks.append(
            _run_ssh(
                values,
                f"cd {quoted_dir} && {_docker_cmd(f'compose -f {shlex.quote(compose_file)} config --services >/dev/null')}",
                "ssh:compose_services",
            )
        )
    else:
        checks.append(
            _result("ssh:server_dir", "fail", "PHASE9_SERVER_SUPABASE_DIR is missing", blocking=True)
        )
    if server_dir and kong_yml:
        quoted_dir = shlex.quote(server_dir)
        checks.append(
            _run_ssh(
                values,
                f"test -f {quoted_dir}/{shlex.quote(kong_yml)}",
                "ssh:kong_yml",
            )
        )
    else:
        checks.append(
            _result("ssh:kong_yml", "fail", "Kong config path is missing", blocking=True)
        )
    checks.append(
        _run_ssh(
            values,
            _docker_cmd("ps --format '{{.Names}}' >/dev/null"),
            "ssh:docker_ps",
        )
    )
    if server_dir:
        quoted_dir = shlex.quote(server_dir)
        quoted_compose = shlex.quote(compose_file)
        auth_exec_cmd = _docker_cmd(f"compose -f {quoted_compose} exec -T auth sh -lc 'true'")
        totp_runtime_cmd = _docker_cmd(
            "compose -f "
            f"{quoted_compose} exec -T auth sh -lc "
            "'test \"${GOTRUE_MFA_TOTP_ENROLL_ENABLED:-true}\" != \"false\" "
            "&& test \"${GOTRUE_MFA_TOTP_VERIFY_ENABLED:-true}\" != \"false\"'"
        )
        compose_config_cmd = _docker_cmd(f"compose -f {quoted_compose} config")
        runtime_mfa_cmd = _docker_cmd(
            "compose -f "
            f"{quoted_compose} exec -T auth sh -lc "
            "\"env | grep -E '^(GOTRUE_MFA|MFA_TOTP|MFA_PHONE|MFA_MAX_ENROLLED_FACTORS)' || true\""
        )
        auth_exec, _ = _run_ssh_capture(
            values,
            f"cd {quoted_dir} && {auth_exec_cmd}",
            "ssh:auth_exec",
            blocking=True,
            success_detail="auth container is reachable via docker compose exec",
            failure_detail="cannot exec into auth container via docker compose",
        )
        checks.append(auth_exec)
        totp_enabled, _ = _run_ssh_capture(
            values,
            " && ".join(
                [
                    f"cd {quoted_dir}",
                    totp_runtime_cmd,
                ]
            ),
            "ssh:gotrue_totp_not_disabled",
            blocking=True,
            success_detail="runtime auth env keeps TOTP enabled/default-enabled",
            failure_detail="runtime auth env disables TOTP or auth exec failed",
        )
        checks.append(totp_enabled)
        compose_mfa, compose_mfa_out = _run_ssh_capture(
            values,
            " && ".join(
                [
                    f"cd {quoted_dir}",
                    f"{compose_config_cmd} | "
                    "grep -E 'GOTRUE_MFA_TOTP|GOTRUE_MFA_PHONE|MFA_TOTP|MFA_PHONE|MFA_MAX_ENROLLED_FACTORS' || true",
                ]
            ),
            "ssh:compose_mfa_passthrough",
        )
        compose_mfa.detail = "compose MFA passthrough: " + (
            _compact_output(compose_mfa_out)
            if compose_mfa_out
            else "no explicit MFA passthrough lines found"
        )
        checks.append(compose_mfa)
        runtime_mfa, runtime_mfa_out = _run_ssh_capture(
            values,
            " && ".join(
                [
                    f"cd {quoted_dir}",
                    runtime_mfa_cmd,
                ]
            ),
            "ssh:auth_runtime_mfa_env",
        )
        runtime_mfa.detail = "auth runtime MFA env: " + (
            _compact_output(runtime_mfa_out)
            if runtime_mfa_out
            else "no explicit MFA env vars found (TOTP may still be default-enabled)"
        )
        checks.append(runtime_mfa)
        business_dsn, business_dsn_out = _run_ssh_capture(
            values,
            " && ".join(
                [
                    f"cd {quoted_dir}",
                    f"grep '^BUSINESS_DB_DSN=' .env || true",
                ]
            ),
            "ssh:business_db_dsn_env",
        )
        business_dsn.detail = (
            "BUSINESS_DB_DSN already configured in remote .env"
            if business_dsn_out.strip()
            else "BUSINESS_DB_DSN is not configured in remote .env"
        )
        business_dsn.status = "pass" if business_dsn_out.strip() else "warn"
        checks.append(business_dsn)
        dbs_check, dbs_out = _run_ssh_capture(
            values,
            " && ".join(
                [
                    f"cd {quoted_dir}",
                    _compose_psql_cmd(
                        compose_file,
                        "select datname from pg_database where datistemplate = false order by datname;",
                    ),
                ]
            ),
            "ssh:postgres_databases",
        )
        dbs_check.detail = "postgres user databases: " + (
            _compact_output(dbs_out) if dbs_out.strip() else "(none)"
        )
        checks.append(dbs_check)
        business_role, business_role_out = _run_ssh_capture(
            values,
            " && ".join(
                [
                    f"cd {quoted_dir}",
                    _compose_psql_cmd(
                        compose_file,
                        "select rolname from pg_roles where rolname = 'costflow_business';",
                    ),
                ]
            ),
            "ssh:business_role",
        )
        if business_role_out.strip():
            business_role.detail = "restricted Postgres role costflow_business already exists"
            business_role.status = "pass"
        else:
            business_role.detail = "restricted Postgres role costflow_business does not exist yet"
            business_role.status = "warn"
        checks.append(business_role)

    if supabase_url:
        checks.append(
            _http_probe(
                f"{supabase_url}/auth/v1/health",
                "http:gotrue_health",
                expect={200},
                blocking=False,
            )
        )
        checks.append(
            _http_probe(
                f"{supabase_url}/business-api/health",
                "http:business_api_health",
                expect={200},
                blocking=False,
            )
        )
        checks.append(
            _http_probe(
                f"{supabase_url}/business-api/docs",
                "http:business_api_docs",
                expect={404},
                blocking=False,
            )
        )
    else:
        checks.append(
            _result("http:supabase_url", "fail", "PHASE9_SUPABASE_URL is missing", blocking=True)
        )

    blockers = [asdict(check) for check in checks if check.blocking and check.status == "fail"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "env_path": str(env_path),
        "checks": [asdict(check) for check in checks],
        "blocking_failures": blockers,
        "blocking_failure_count": len(blockers),
        "ready": len(blockers) == 0,
    }


def _print_report(report: dict[str, Any]) -> None:
    print(f"phase9 remote preflight env: {report['env_path']}")
    print("secret values were not printed")
    for check in report["checks"]:
        print(f"[{check['status'].upper():4}] {check['name']} - {check['detail']}")
    print(f"blocking failures: {report['blocking_failure_count']}")
    print(f"ready: {report['ready']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = build_report(args.path)
    _print_report(report)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"json report written: {args.json_out}")
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

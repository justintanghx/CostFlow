"""Harden the Phase 9A admin_service deployment.

This script is intentionally narrow. It only makes the Phase 9A release-gate
admin-service controls explicit in production:

- FastAPI docs/OpenAPI disabled
- public account requests disabled

It does not touch business data, Auth users, COS manifests, or promote state.
"""

from __future__ import annotations

import argparse
import difflib
import json
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from phase9_business_api_deploy import (  # noqa: E402
    _copy_remote_file,
    _docker_cmd,
    _read_remote_text,
    _ssh,
    _ssh_base,
    _upload_text,
    _upsert_env_lines,
)
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402

DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"
LOCAL_ADMIN_SERVICE_DIR = ROOT / "admin_service"
REMOTE_ENV_FILE = ".env"
ADMIN_SERVICE_ENV_DEFAULTS = {
    "ADMIN_API_ENABLE_DOCS": "0",
    "ALLOW_PUBLIC_ACCOUNT_REQUESTS": "0",
}
ADMIN_COMPOSE_ENV_LINES = {
    "ADMIN_API_ENABLE_DOCS": '      ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"',
    "ALLOW_PUBLIC_ACCOUNT_REQUESTS": (
        '      ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"'
    ),
}


@dataclass(frozen=True)
class StepResult:
    name: str
    status: str
    detail: str


def _step(name: str, status: str, detail: str) -> StepResult:
    return StepResult(name=name, status=status, detail=detail)


def _remote_paths(values: dict[str, str]) -> dict[str, str]:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    return {
        "server_dir": server_dir,
        "env_path": f"{server_dir}/{REMOTE_ENV_FILE}",
        "compose_path": f"{server_dir}/{compose_file}",
        "compose_file": compose_file,
    }


def _find_service_bounds(lines: list[str], service_name: str) -> tuple[int, int] | None:
    start = -1
    marker = f"  {service_name}:"
    for index, line in enumerate(lines):
        if line.rstrip() == marker:
            start = index
            break
    if start < 0:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.startswith("  ") and not line.startswith("    ") and line.strip().endswith(":"):
            end = index
            break
    return start, end


def _find_environment_bounds(lines: list[str], start: int, end: int) -> tuple[int, int] | None:
    env_start = -1
    for index in range(start + 1, end):
        if lines[index].rstrip() == "    environment:":
            env_start = index
            break
    if env_start < 0:
        return None
    env_end = end
    for index in range(env_start + 1, end):
        line = lines[index]
        if line.startswith("    ") and not line.startswith("      "):
            env_end = index
            break
    return env_start, env_end


def _compose_admin_service_patched(text: str) -> str:
    lines = text.splitlines()
    bounds = _find_service_bounds(lines, "admin_service")
    if bounds is None:
        raise RuntimeError("admin_service service block not found in compose")
    service_start, service_end = bounds
    env_bounds = _find_environment_bounds(lines, service_start, service_end)
    if env_bounds is None:
        insert_at = service_start + 1
        lines[insert_at:insert_at] = ["    environment:", *ADMIN_COMPOSE_ENV_LINES.values()]
    else:
        env_start, env_end = env_bounds
        existing: dict[str, int] = {}
        for index in range(env_start + 1, env_end):
            stripped = lines[index].strip()
            key = stripped.split(":", 1)[0].split("=", 1)[0].strip("- ")
            if key:
                existing[key] = index
        insert_at = env_end
        for key, rendered in ADMIN_COMPOSE_ENV_LINES.items():
            if key in existing:
                lines[existing[key]] = rendered
            else:
                lines.insert(insert_at, rendered)
                insert_at += 1
    output = "\n".join(lines)
    if text.endswith("\n") or not output.endswith("\n"):
        output += "\n"
    return output


def _sync_admin_service_dir(values: dict[str, str]) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    tar_cmd = ["tar", "-C", str(ROOT), "-czf", "-", "admin_service"]
    ssh_cmd = [*_ssh_base(values), f"cd {shlex.quote(server_dir)} && tar -xzf -"]
    tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
    try:
        ssh_proc = subprocess.run(
            ssh_cmd,
            check=False,
            stdin=tar_proc.stdout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    finally:
        if tar_proc.stdout is not None:
            tar_proc.stdout.close()
        tar_proc.wait(timeout=60)
    if ssh_proc.returncode != 0:
        raise RuntimeError((ssh_proc.stderr or ssh_proc.stdout or "").strip() or "cannot sync admin_service")


def build_plan(values: dict[str, str]) -> dict[str, Any]:
    paths = _remote_paths(values)
    env_text = _read_remote_text(values, paths["env_path"])
    compose_text = _read_remote_text(values, paths["compose_path"])
    env_new = _upsert_env_lines(env_text, ADMIN_SERVICE_ENV_DEFAULTS)
    compose_new = _compose_admin_service_patched(compose_text)
    env_changed = env_new != env_text
    compose_changed = compose_new != compose_text
    return {
        **paths,
        "env_changed": env_changed,
        "compose_changed": compose_changed,
        "env_diff": "".join(
            difflib.unified_diff(
                env_text.splitlines(keepends=True),
                env_new.splitlines(keepends=True),
                fromfile=paths["env_path"],
                tofile=paths["env_path"],
            )
        ),
        "compose_diff": "".join(
            difflib.unified_diff(
                compose_text.splitlines(keepends=True),
                compose_new.splitlines(keepends=True),
                fromfile=paths["compose_path"],
                tofile=paths["compose_path"],
            )
        ),
        "env_new": env_new,
        "compose_new": compose_new,
    }


def _probe_remote(values: dict[str, str], server_dir: str) -> dict[str, str]:
    remote = f"""
set -eu
cd {shlex.quote(server_dir)}
for path in /admin-api/docs /admin-api/openapi.json /admin-api/account-requests /admin-api/admin/users /business-api/version; do
  method=GET
  data=''
  if [ "$path" = "/admin-api/account-requests" ]; then
    method=POST
    data='-H Content-Type:application/json --data {{"username":"phase9-harden-check"}}'
  fi
  code=$(sh -c "curl -sk -m 15 -o /dev/null -w '%{{http_code}}' -X $method $data https://localhost:8443$path" || true)
  echo "$path=$code"
done
"""
    completed = _ssh(values, remote, timeout=80)
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "").strip() or "remote probes failed")
    result: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip()
    return result


def apply_plan(values: dict[str, str], plan: dict[str, Any]) -> list[StepResult]:
    steps: list[StepResult] = []
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    server_dir = str(plan["server_dir"])
    compose_file = str(plan["compose_file"])

    _sync_admin_service_dir(values)
    steps.append(_step("sync:admin_service", "pass", "admin_service directory synced to server"))

    if plan["env_changed"]:
        backup = f"{env_path}.bak-phase9-admin-hardening-{timestamp}"
        _copy_remote_file(values, env_path, backup)
        _upload_text(values, str(plan["env_new"]), env_path)
        steps.append(_step("patch:env", "pass", f"updated remote env with backup {backup}"))
    else:
        steps.append(_step("patch:env", "skip", "remote env already has Phase 9A admin flags"))

    if plan["compose_changed"]:
        backup = f"{compose_path}.bak-phase9-admin-hardening-{timestamp}"
        _copy_remote_file(values, compose_path, backup)
        _upload_text(values, str(plan["compose_new"]), compose_path)
        steps.append(_step("patch:compose", "pass", f"updated compose with backup {backup}"))
    else:
        steps.append(_step("patch:compose", "skip", "compose already has Phase 9A admin flags"))

    verify = _ssh(
        values,
        f"cd {shlex.quote(server_dir)} && {_docker_cmd(f'compose -f {shlex.quote(compose_file)} config --services')}",
        timeout=120,
    )
    if verify.returncode != 0:
        raise RuntimeError((verify.stderr or verify.stdout or "").strip() or "compose verification failed")
    steps.append(_step("verify:compose", "pass", "docker compose config --services succeeded"))

    restart = _ssh(
        values,
        f"cd {shlex.quote(server_dir)} && {_docker_cmd(f'compose -f {shlex.quote(compose_file)} up -d --build admin_service')}",
        timeout=240,
    )
    if restart.returncode != 0:
        raise RuntimeError((restart.stderr or restart.stdout or "").strip() or "admin_service rebuild failed")
    steps.append(_step("restart:admin_service", "pass", "admin_service rebuilt and restarted"))

    probes = _probe_remote(values, server_dir)
    expected = {
        "/admin-api/docs": "404",
        "/admin-api/openapi.json": "404",
        "/admin-api/account-requests": "404",
        "/admin-api/admin/users": "401",
        "/business-api/version": "426",
    }
    mismatches = [f"{path}={probes.get(path)} expected {code}" for path, code in expected.items() if probes.get(path) != code]
    if mismatches:
        raise RuntimeError("post-hardening probes failed: " + "; ".join(mismatches))
    steps.append(_step("verify:http", "pass", "admin docs/account-requests closed and version gate intact"))
    return steps


def _report(mode: str, steps: list[StepResult], plan: dict[str, Any] | None, error: str = "") -> dict[str, Any]:
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "ready": not error and all(step.status in {"pass", "skip"} for step in steps),
        "error": error,
        "steps": [asdict(step) for step in steps],
        "plan": {
            key: value
            for key, value in (plan or {}).items()
            if key not in {"env_new", "compose_new"}
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    steps: list[StepResult] = []
    plan: dict[str, Any] | None = None
    error = ""
    try:
        plan = build_plan(values)
        steps.extend(
            [
                _step("inspect:env", "pass", "read remote env file"),
                _step("inspect:compose", "pass", "read remote compose file"),
                _step(
                    "plan:changes",
                    "pass",
                    f"env_changed={plan['env_changed']} compose_changed={plan['compose_changed']}",
                ),
            ]
        )
        if args.apply:
            steps.extend(apply_plan(values, plan))
        else:
            steps.append(_step("apply", "skip", "dry-run only; no remote files were changed"))
    except Exception as exc:  # noqa: BLE001 - evidence should capture the operational blocker.
        error = str(exc)
    report = _report("apply" if args.apply else "dry-run", steps, plan, error=error)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

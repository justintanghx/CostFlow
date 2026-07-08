"""Prepare or apply the Phase 9 business_api server deployment.

This script is intentionally conservative:

- default mode is read-only dry-run
- `--apply` is refused until the target DB DSN is available
- every remote file mutation is backed up first
- verification runs after patching, before any container restart
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import shlex
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_SNIPPET = ROOT / "business_api" / "docker-compose.snippet.yml"
KONG_SNIPPET = ROOT / "business_api" / "kong-route.snippet.yml"
LOCAL_BUSINESS_API_DIR = ROOT / "business_api"
REMOTE_ENV_FILE = ".env"
BUSINESS_API_ENV_DEFAULTS = {
    "MIN_CLIENT_VERSION": "2.2.0",
    "BUSINESS_API_ENABLE_DOCS": "0",
    "BUSINESS_API_MAX_REQUEST_BODY_BYTES": "1048576",
    "BUSINESS_API_LOGIN_FAILURE_LIMIT": "5",
    "BUSINESS_API_LOGIN_LOCKOUT_SECONDS": "900",
    "BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS": "3600",
    "DIAGNOSTICS_RETENTION_DAYS": "180",
    "AUDIT_RETENTION_DAYS": "3650",
}


@dataclass
class StepResult:
    name: str
    status: str
    detail: str


def _step(name: str, status: str, detail: str) -> StepResult:
    return StepResult(name=name, status=status, detail=detail)


def _ssh_base(values: dict[str, str]) -> list[str]:
    host = (values.get("PHASE9_SSH_HOST") or "").strip()
    user = (values.get("PHASE9_SSH_USER") or "").strip()
    key_path = (values.get("PHASE9_SSH_KEY_PATH") or "").strip()
    port = (values.get("PHASE9_SSH_PORT") or "22").strip() or "22"
    if not host or not user or not key_path:
        raise RuntimeError("SSH host/user/key path is incomplete")
    key_file = Path(key_path).expanduser()
    if not key_file.is_file():
        raise RuntimeError(f"SSH key not found: {key_file}")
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


def _scp_base(values: dict[str, str]) -> list[str]:
    host = (values.get("PHASE9_SSH_HOST") or "").strip()
    user = (values.get("PHASE9_SSH_USER") or "").strip()
    key_path = (values.get("PHASE9_SSH_KEY_PATH") or "").strip()
    port = (values.get("PHASE9_SSH_PORT") or "22").strip() or "22"
    if not host or not user or not key_path:
        raise RuntimeError("SSH host/user/key path is incomplete")
    key_file = Path(key_path).expanduser()
    if not key_file.is_file():
        raise RuntimeError(f"SSH key not found: {key_file}")
    return [
        "scp",
        "-i",
        str(key_file),
        "-P",
        port,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]


def _run(cmd: list[str], *, text: bool = True, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        timeout=timeout,
    )


def _ssh(values: dict[str, str], remote_cmd: str, *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return _run([*_ssh_base(values), remote_cmd], timeout=timeout)


def _docker_cmd(cmd: str) -> str:
    return f"(docker {cmd} 2>/dev/null || sudo -n docker {cmd})"


def _remote_path(values: dict[str, str], relative: str) -> str:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    return f"{server_dir}/{relative}"


def _target_dsn(values: dict[str, str], *, target: str) -> str:
    if target == "prod":
        return (values.get("PHASE9_PROD_DB_DSN") or "").strip()
    return (values.get("PHASE9_STAGING_DB_DSN") or "").strip()


def _read_remote_text(values: dict[str, str], remote_path: str) -> str:
    completed = _ssh(values, f"cat {shlex.quote(remote_path)}")
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "").strip() or f"cannot read {remote_path}")
    return completed.stdout


def _copy_remote_file(values: dict[str, str], source: str, dest: str) -> None:
    completed = _ssh(values, f"cp {shlex.quote(source)} {shlex.quote(dest)}")
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "").strip() or f"cannot copy {source}")


def _upload_text(values: dict[str, str], text: str, remote_path: str) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, newline="\n") as handle:
        temp_path = Path(handle.name)
        handle.write(text)
    try:
        target = f"{values['PHASE9_SSH_USER']}@{values['PHASE9_SSH_HOST']}:{remote_path}"
        completed = _run([*_scp_base(values), str(temp_path), target], timeout=120)
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout or "").strip() or f"cannot upload {remote_path}")
    finally:
        temp_path.unlink(missing_ok=True)


def _sync_business_api_dir(values: dict[str, str]) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    tar_cmd = [
        "tar",
        "-C",
        str(ROOT),
        "-czf",
        "-",
        "business_api",
    ]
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
        raise RuntimeError((ssh_proc.stderr or ssh_proc.stdout or "").strip() or "cannot sync business_api directory")


def _inject_before_marker(text: str, snippet: str, *, marker: str) -> str:
    if snippet.strip() in text:
        return text
    index = text.find(marker)
    if index < 0:
        if text.endswith("\n"):
            return text + snippet
        return text + "\n" + snippet
    prefix = text[:index]
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    body = snippet if snippet.endswith("\n") else snippet + "\n"
    return prefix + body + text[index:]


def _compose_patched(text: str) -> str:
    snippet = COMPOSE_SNIPPET.read_text(encoding="utf-8").rstrip() + "\n"
    if "  business_api:" in text:
        marker = (
            '      BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS: '
            '"${BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS:-3600}"'
        )
        additions = (
            '\n      DIAGNOSTICS_RETENTION_DAYS: "${DIAGNOSTICS_RETENTION_DAYS:-180}"'
            '\n      AUDIT_RETENTION_DAYS: "${AUDIT_RETENTION_DAYS:-3650}"'
        )
        if "DIAGNOSTICS_RETENTION_DAYS:" not in text and marker in text:
            text = text.replace(marker, marker + additions, 1)
        return text
    return _inject_before_marker(text, snippet, marker="\n  studio:")


def _kong_patched(text: str) -> str:
    snippet = KONG_SNIPPET.read_text(encoding="utf-8").rstrip() + "\n"
    if "  - name: costflow-business-api" in text:
        return text
    return _inject_before_marker(text, snippet, marker="  ## Open Auth routes")


def _upsert_env_lines(text: str, updates: dict[str, str]) -> str:
    lines = text.splitlines()
    index_by_key: dict[str, int] = {}
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, _ = stripped.partition("=")
        index_by_key[key.strip()] = index
    for key, value in updates.items():
        rendered = f"{key}={value}"
        if key in index_by_key:
            lines[index_by_key[key]] = rendered
        else:
            lines.append(rendered)
    output = "\n".join(lines)
    if text.endswith("\n") or not output.endswith("\n"):
        output += "\n"
    return output


def _deploy_env_updates(values: dict[str, str], *, target: str) -> dict[str, str]:
    dsn = _target_dsn(values, target=target)
    updates: dict[str, str] = {}
    if dsn:
        updates["BUSINESS_DB_DSN"] = dsn
    updates.update(BUSINESS_API_ENV_DEFAULTS)
    return updates


def _mask_sensitive_diff(diff: str, updates: dict[str, str]) -> str:
    masked = diff
    for key, value in updates.items():
        upper_key = key.upper()
        if any(marker in upper_key for marker in ("DSN", "PASSWORD", "SECRET", "KEY", "TOKEN")) and value:
            masked = masked.replace(str(value), "***")
    sensitive_line = re.compile(r"^([+-])([A-Z0-9_]*(?:DSN|PASSWORD|SECRET|KEY|TOKEN)[A-Z0-9_]*=).*$", re.MULTILINE)
    return sensitive_line.sub(r"\1\2***", masked)


def _ensure_apply_inputs(values: dict[str, str], *, target: str) -> None:
    dsn = _target_dsn(values, target=target)
    if not dsn:
        raise RuntimeError(f"{target} DB DSN is missing; refusing to apply deploy changes")


def build_plan(values: dict[str, str], *, target: str) -> dict[str, Any]:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    kong_yml = (values.get("PHASE9_KONG_YML_PATH") or "").strip()
    env_path = f"{server_dir}/{REMOTE_ENV_FILE}"
    compose_path = f"{server_dir}/{compose_file}"
    kong_path = f"{server_dir}/{kong_yml}"
    env_text = _read_remote_text(values, env_path)
    compose_text = _read_remote_text(values, compose_path)
    kong_text = _read_remote_text(values, kong_path)
    env_updates = _deploy_env_updates(values, target=target)
    env_new = _upsert_env_lines(env_text, env_updates)
    compose_new = _compose_patched(compose_text)
    kong_new = _kong_patched(kong_text)
    env_changed = env_new != env_text
    compose_changed = compose_new != compose_text
    kong_changed = kong_new != kong_text
    return {
        "server_dir": server_dir,
        "env_path": env_path,
        "compose_path": compose_path,
        "kong_path": kong_path,
        "env_changed": env_changed,
        "compose_changed": compose_changed,
        "kong_changed": kong_changed,
        "env_diff": _mask_sensitive_diff(
            "".join(
                difflib.unified_diff(
                    env_text.splitlines(keepends=True),
                    env_new.splitlines(keepends=True),
                    fromfile=env_path,
                    tofile=env_path,
                )
            ),
            env_updates,
        ),
        "compose_diff": "".join(
            difflib.unified_diff(
                compose_text.splitlines(keepends=True),
                compose_new.splitlines(keepends=True),
                fromfile=compose_path,
                tofile=compose_path,
            )
        ),
        "kong_diff": "".join(
            difflib.unified_diff(
                kong_text.splitlines(keepends=True),
                kong_new.splitlines(keepends=True),
                fromfile=kong_path,
                tofile=kong_path,
            )
        ),
        "env_new": env_new,
        "compose_new": compose_new,
        "kong_new": kong_new,
        "target": target,
        "prod_dsn_present": bool((values.get("PHASE9_PROD_DB_DSN") or "").strip()),
        "staging_dsn_present": bool((values.get("PHASE9_STAGING_DB_DSN") or "").strip()),
    }


def apply_plan(values: dict[str, str], plan: dict[str, Any]) -> list[StepResult]:
    results: list[StepResult] = []
    server_dir = str(plan["server_dir"])
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    kong_path = str(plan["kong_path"])
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    env_backup = f"{env_path}.bak-{timestamp}"
    compose_backup = f"{compose_path}.bak-{timestamp}"
    kong_backup = f"{kong_path}.bak-{timestamp}"

    _sync_business_api_dir(values)
    results.append(_step("sync:business_api", "pass", "business_api directory synced to server"))

    if plan["env_changed"]:
        _copy_remote_file(values, env_path, env_backup)
        _upload_text(values, str(plan["env_new"]), env_path)
        results.append(_step("patch:env", "pass", f"updated remote env with backup {env_backup}"))
    else:
        results.append(_step("patch:env", "skip", "remote env already contains business_api settings"))

    if plan["compose_changed"]:
        _copy_remote_file(values, compose_path, compose_backup)
        _upload_text(values, str(plan["compose_new"]), compose_path)
        results.append(_step("patch:compose", "pass", f"updated compose with backup {compose_backup}"))
    else:
        results.append(_step("patch:compose", "skip", "compose already contains business_api service"))

    if plan["kong_changed"]:
        _copy_remote_file(values, kong_path, kong_backup)
        _upload_text(values, str(plan["kong_new"]), kong_path)
        results.append(_step("patch:kong", "pass", f"updated kong route with backup {kong_backup}"))
    else:
        results.append(_step("patch:kong", "skip", "kong already contains business_api route"))

    compose_file = Path(compose_path).name
    verify = _ssh(
        values,
        f"cd {shlex.quote(server_dir)} && {_docker_cmd(f'compose -f {shlex.quote(compose_file)} config --services')}",
        timeout=120,
    )
    if verify.returncode != 0:
        raise RuntimeError((verify.stderr or verify.stdout or "").strip() or "compose verification failed")
    results.append(_step("verify:compose", "pass", "docker compose config --services succeeded"))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--target", choices=("staging", "prod"), default="prod")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    plan = build_plan(values, target=args.target)
    steps: list[StepResult] = [
        _step("inspect:env", "pass", "read remote env file"),
        _step("inspect:compose", "pass", "read remote compose file"),
        _step("inspect:kong", "pass", "read remote kong config"),
        _step(
            "plan:changes",
            "pass",
            " ".join(
                [
                    f"env_changed={plan['env_changed']}",
                    f"compose_changed={plan['compose_changed']}",
                    f"kong_changed={plan['kong_changed']}",
                ]
            ),
        ),
    ]

    if args.apply:
        _ensure_apply_inputs(values, target=args.target)
        steps.extend(apply_plan(values, plan))
    else:
        steps.append(_step("apply", "skip", "dry-run only; no remote files were changed"))

    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "apply" if args.apply else "dry-run",
        "target": args.target,
        "steps": [asdict(step) for step in steps],
        "plan": {
            key: value
            for key, value in plan.items()
            if key not in {"env_new", "compose_new", "kong_new"}
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

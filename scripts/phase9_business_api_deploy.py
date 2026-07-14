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
import hashlib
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
    "MIN_CLIENT_VERSION": "2.2.1",
    "BUSINESS_API_ENABLE_DOCS": "0",
    "BUSINESS_API_MAX_REQUEST_BODY_BYTES": "1048576",
    "BUSINESS_API_LOGIN_FAILURE_LIMIT": "5",
    "BUSINESS_API_LOGIN_LOCKOUT_SECONDS": "900",
    "BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS": "3600",
    "DIAGNOSTICS_RETENTION_DAYS": "180",
    "AUDIT_RETENTION_DAYS": "3650",
}
ROLLBACK_SCHEMA = "costflow.business_api_deploy_rollback.v1"
PUBLIC_REOPEN_SCHEMA = "costflow.public_8443_reopen_plan.v1"
PUBLIC_REOPEN_VALIDATION_SCHEMA = "costflow.public_8443_reopen_validation.v1"
_PUBLIC_REOPEN_ACTIONS = {
    "close": "deletefirewallrules",
    "reopen": "createfirewallrules",
    "verify_reopened": "describefirewallrules",
}
_SENSITIVE_OPERATION_TOKENS = (
    "password=",
    "secret=",
    "token=",
    "private_key=",
    "access_key=",
)


@dataclass
class StepResult:
    name: str
    status: str
    detail: str


def _step(name: str, status: str, detail: str) -> StepResult:
    return StepResult(name=name, status=status, detail=detail)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _clean_sha256(value: object, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != 64 or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError(f"{field} must be a SHA-256 digest")
    return clean


def _load_public_reopen_evidence(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"public 8443 reopen evidence is unreadable: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != PUBLIC_REOPEN_SCHEMA:
        raise ValueError(f"public 8443 reopen schema must equal {PUBLIC_REOPEN_SCHEMA}")
    if payload.get("scope") != "public_8443_only":
        raise ValueError("public 8443 reopen evidence scope must equal public_8443_only")
    identities = payload.get("public_rule_identities")
    if (
        not isinstance(identities, list)
        or not identities
        or any(not isinstance(item, str) or not item.strip() for item in identities)
    ):
        raise ValueError("public 8443 reopen evidence has no rule identities")
    operations = payload.get("operations")
    if not isinstance(operations, dict) or set(operations) != {
        "close",
        "reopen",
        "verify_reopened",
    }:
        raise ValueError("public 8443 reopen operations are incomplete")
    if any(not isinstance(operations[name], list) or not operations[name] for name in operations):
        raise ValueError("public 8443 reopen operation sets must be non-empty")
    expected_identities = sorted(identities)
    for operation_name, expected_action in _PUBLIC_REOPEN_ACTIONS.items():
        seen: list[str] = []
        for entry in operations[operation_name]:
            if not isinstance(entry, dict) or set(entry) != {
                "rule_identity",
                "protocol",
                "port",
                "argv",
            }:
                raise ValueError(
                    f"public 8443 {operation_name} operation shape is invalid"
                )
            identity = str(entry.get("rule_identity") or "").strip()
            argv = entry.get("argv")
            if (
                identity not in identities
                or identity in seen
                or str(entry.get("protocol") or "").lower() != "tcp"
                or entry.get("port") != 8443
                or not isinstance(argv, list)
                or not argv
                or any(not isinstance(argument, str) or not argument.strip() for argument in argv)
            ):
                raise ValueError(
                    f"public 8443 {operation_name} operation is not bound to TCP/8443"
                )
            lowered = " ".join(argv).lower()
            if any(token in lowered for token in _SENSITIVE_OPERATION_TOKENS):
                raise ValueError(
                    f"public 8443 {operation_name} operation contains an inline secret"
                )
            if (
                Path(argv[0]).name.lower() not in {"tccli", "tccli.exe"}
                or len(argv) < 3
                or argv[1].lower() != "lighthouse"
                or argv[2].lower() != expected_action
                or "--InstanceId" not in argv
                or "--region" not in argv
            ):
                raise ValueError(
                    f"public 8443 {operation_name} operation is not the expected provider action"
                )
            if operation_name != "verify_reopened" and not (
                "--FirewallRules.0.Protocol" in argv
                and "TCP" in argv
                and "--FirewallRules.0.Port" in argv
                and "8443" in argv
            ):
                raise ValueError(
                    f"public 8443 {operation_name} operation does not bind its provider rule"
                )
            seen.append(identity)
        if sorted(seen) != expected_identities:
            raise ValueError(
                f"public 8443 {operation_name} operations do not cover every rule identity"
            )
    if payload.get("internal_container_changes") != []:
        raise ValueError("public 8443 reopen evidence changes internal container communication")

    descriptor = payload.get("validation_artifact")
    descriptor = descriptor if isinstance(descriptor, dict) else {}
    raw_validation_path = Path(str(descriptor.get("path") or ""))
    validation_path = (
        raw_validation_path
        if raw_validation_path.is_absolute()
        else resolved.parent / raw_validation_path
    ).resolve()
    expected_validation_sha256 = _clean_sha256(
        descriptor.get("sha256"),
        field="public 8443 reopen validation",
    )
    if not validation_path.is_file():
        raise ValueError(f"public 8443 reopen validation is missing: {validation_path}")
    if _sha256_file(validation_path) != expected_validation_sha256:
        raise ValueError("public 8443 reopen validation SHA-256 mismatch")
    try:
        validation = json.loads(validation_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"public 8443 reopen validation is unreadable: {exc}") from exc
    if not isinstance(validation, dict) or validation.get("schema") != PUBLIC_REOPEN_VALIDATION_SCHEMA:
        raise ValueError("public 8443 reopen validation schema is invalid")
    if validation.get("mode") != "provider_read_only" or validation.get("exit_code") != 0:
        raise ValueError("public 8443 reopen validation did not pass provider read-only verification")
    if validation.get("public_rule_identities") != identities:
        raise ValueError("public 8443 reopen validation rule identities do not match")
    if validation.get("protocol") != "tcp" or validation.get("port") != 8443:
        raise ValueError("public 8443 reopen validation does not bind TCP/8443")
    if validation.get("command_set_sha256") != _canonical_sha256(operations):
        raise ValueError("public 8443 reopen validation command-set hash does not match")
    original_rules_sha256 = _clean_sha256(
        validation.get("original_public_rules_sha256"),
        field="original public rules",
    )
    plan_original_rules_sha256 = payload.get("original_public_rules_sha256")
    if plan_original_rules_sha256 is not None and (
        _clean_sha256(plan_original_rules_sha256, field="plan original public rules")
        != original_rules_sha256
    ):
        raise ValueError("public 8443 reopen validation does not bind original rules")
    return {
        "path": str(resolved),
        "sha256": _sha256_file(resolved),
        "validation_path": str(validation_path),
        "validation_sha256": expected_validation_sha256,
        "public_rule_identities": identities,
        "original_public_rules_sha256": original_rules_sha256,
        "operations": operations,
    }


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


def _required_apply_value(value: object, *, option: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        raise SystemExit(f"{option} is required with --apply")
    return clean


def _validate_apply_rollback_inputs(
    *,
    cutover_run_id: object,
    operator_identity: object,
    public_8443_reopen_evidence: Path | None,
    rollback_evidence_out: Path | None,
) -> tuple[str, str, Path, Path, dict[str, Any]]:
    run_id = _required_apply_value(cutover_run_id, option="--cutover-run-id")
    operator = _required_apply_value(operator_identity, option="--operator-identity")
    if public_8443_reopen_evidence is None:
        raise SystemExit("--public-8443-reopen-evidence is required with --apply")
    reopen_path = public_8443_reopen_evidence.expanduser().resolve()
    if rollback_evidence_out is None:
        raise SystemExit("--rollback-evidence-out is required with --apply")
    rollback_path = rollback_evidence_out.expanduser().resolve()
    if rollback_path.exists():
        raise ValueError(
            f"refusing to overwrite immutable rollback evidence: {rollback_path}"
        )
    reopen = _load_public_reopen_evidence(reopen_path)
    return run_id, operator, reopen_path, rollback_path, reopen


def _preserve_remote_rollback_bundle(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    generated_at: datetime,
) -> dict[str, Any]:
    server_dir = str(plan["server_dir"]).rstrip("/")
    timestamp = generated_at.strftime("%Y%m%dT%H%M%SZ")
    root = f"{server_dir}/.costflow-rollback/business-api-{timestamp}"
    source_archive = f"{root}/business_api.before.tar.gz"
    env_backup = f"{root}/env.before"
    compose_backup = f"{root}/compose.before"
    kong_backup = f"{root}/kong.before"
    protected_paths = [source_archive, env_backup, compose_backup, kong_backup]
    ensure_absent = " && ".join(
        f"test ! -e {shlex.quote(path)}" for path in protected_paths
    )
    archive_command = (
        "set -eu; umask 077; "
        f"mkdir -p {shlex.quote(root)}; {ensure_absent}; "
        f"test -d {shlex.quote(f'{server_dir}/business_api')}; "
        f"tar -C {shlex.quote(server_dir)} -czf {shlex.quote(source_archive)} "
        "business_api; "
        f"sha256sum {shlex.quote(source_archive)}"
    )
    completed = _ssh(values, archive_command, timeout=180)
    if completed.returncode != 0:
        raise RuntimeError(
            (completed.stderr or completed.stdout or "").strip()
            or "cannot preserve prior business_api source"
        )
    source_sha256 = _clean_sha256(
        (completed.stdout or "").strip().split()[0] if completed.stdout else "",
        field="prior business_api source archive",
    )
    _copy_remote_file(values, str(plan["env_path"]), env_backup)
    _copy_remote_file(values, str(plan["compose_path"]), compose_backup)
    _copy_remote_file(values, str(plan["kong_path"]), kong_backup)
    return {
        "root": root,
        "source_archive": source_archive,
        "source_sha256": source_sha256,
        "env_backup": env_backup,
        "compose_backup": compose_backup,
        "kong_backup": kong_backup,
        "timestamp": timestamp,
    }


def _rollback_payload(
    *,
    plan: dict[str, Any],
    cutover_run_id: str,
    operator_identity: str,
    reopen: dict[str, Any],
    preserved: dict[str, Any],
    generated_at: datetime,
) -> dict[str, Any]:
    server_dir = str(plan["server_dir"]).rstrip("/")
    source_archive = str(preserved["source_archive"])
    source_sha256 = str(preserved["source_sha256"])
    failed_source = f"{server_dir}/.costflow-rollback/business_api.failed-{preserved['timestamp']}"
    restore_remote_shell = (
        "set -eu; "
        f"test -f {shlex.quote(source_archive)}; "
        f"test \"$(sha256sum {shlex.quote(source_archive)} | awk '{{print $1}}')\" = "
        f"{shlex.quote(source_sha256)}; "
        f"test ! -e {shlex.quote(failed_source)}; "
        f"if test -e {shlex.quote(f'{server_dir}/business_api')}; then "
        f"mv {shlex.quote(f'{server_dir}/business_api')} {shlex.quote(failed_source)}; fi; "
        f"tar -C {shlex.quote(server_dir)} -xzf {shlex.quote(source_archive)}; "
        f"cp {shlex.quote(str(preserved['env_backup']))} "
        f"{shlex.quote(str(plan['env_path']))}; "
        f"cp {shlex.quote(str(preserved['compose_backup']))} "
        f"{shlex.quote(str(plan['compose_path']))}; "
        f"cp {shlex.quote(str(preserved['kong_backup']))} "
        f"{shlex.quote(str(plan['kong_path']))}"
    )
    compose_file = Path(str(plan["compose_path"])).name
    restart_remote_shell = (
        f"cd {shlex.quote(server_dir)} && "
        f"{_docker_cmd(f'compose -f {shlex.quote(compose_file)} up -d --build business_api diagnostics_retention')} "
        f"&& {_docker_cmd(f'compose -f {shlex.quote(compose_file)} restart kong')}"
    )
    return {
        "schema": ROLLBACK_SCHEMA,
        "release_version": "2.2.2",
        "generated_at": generated_at.isoformat(),
        "ready": True,
        "cutover_run_id": cutover_run_id,
        "operator_identity": operator_identity,
        "prior_business_api": {
            "kind": "source_archive",
            "remote_path": source_archive,
            "sha256": source_sha256,
        },
        "prior_remote_configuration": {
            "env": str(preserved["env_backup"]),
            "compose": str(preserved["compose_backup"]),
            "kong": str(preserved["kong_backup"]),
        },
        "public_8443_reopen_evidence": reopen,
        "commands": {
            "database_cutover_rollback": [
                "python",
                "scripts/phase9_full_cloud_cutover_rollback.py",
                "--target",
                "prod",
                "--cutover-run-id",
                cutover_run_id,
                "--operator-identity",
                operator_identity,
                "--json-out",
                ".planning/2026-07-07-cloud-deploy-cutover/artifacts/"
                "phase9_full_cloud_cutover_rollback_prod.json",
                "--execute",
                "--i-understand-production",
            ],
            "restore_remote_shell": restore_remote_shell,
            "restart_remote_shell": restart_remote_shell,
            "smoke_local": [
                "python",
                "scripts/phase9_business_api_smoke.py",
                "--target",
                "prod-rollback",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--skip-lockout-check",
                "--json-out",
                ".planning/2026-07-07-cloud-deploy-cutover/artifacts/"
                "phase9_business_api_rollback_smoke.json",
            ],
            "public_8443_reopen": reopen["operations"]["reopen"],
            "public_8443_verify_reopened": reopen["operations"]["verify_reopened"],
        },
    }


def _write_immutable_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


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


def apply_plan(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    cutover_run_id: str,
    operator_identity: str,
    public_8443_reopen_evidence: Path,
    rollback_evidence_out: Path,
    generated_at: datetime | None = None,
) -> tuple[list[StepResult], dict[str, Any]]:
    results: list[StepResult] = []
    server_dir = str(plan["server_dir"])
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    kong_path = str(plan["kong_path"])
    run_id, operator, _, rollback_path, reopen = _validate_apply_rollback_inputs(
        cutover_run_id=cutover_run_id,
        operator_identity=operator_identity,
        public_8443_reopen_evidence=public_8443_reopen_evidence,
        rollback_evidence_out=rollback_evidence_out,
    )
    created_at = generated_at or datetime.now(UTC)
    if created_at.tzinfo is None:
        raise ValueError("generated_at must include a timezone")
    created_at = created_at.astimezone(UTC)
    preserved = _preserve_remote_rollback_bundle(
        values,
        plan,
        generated_at=created_at,
    )
    rollback = _rollback_payload(
        plan=plan,
        cutover_run_id=run_id,
        operator_identity=operator,
        reopen=reopen,
        preserved=preserved,
        generated_at=created_at,
    )
    _write_immutable_json(rollback_path, rollback)
    results.append(
        _step(
            "preserve:rollback",
            "pass",
            f"immutable rollback evidence written to {rollback_path}",
        )
    )

    _sync_business_api_dir(values)
    results.append(_step("sync:business_api", "pass", "business_api directory synced to server"))

    if plan["env_changed"]:
        _upload_text(values, str(plan["env_new"]), env_path)
        results.append(
            _step(
                "patch:env",
                "pass",
                f"updated remote env; rollback copy {preserved['env_backup']}",
            )
        )
    else:
        results.append(_step("patch:env", "skip", "remote env already contains business_api settings"))

    if plan["compose_changed"]:
        _upload_text(values, str(plan["compose_new"]), compose_path)
        results.append(
            _step(
                "patch:compose",
                "pass",
                f"updated compose; rollback copy {preserved['compose_backup']}",
            )
        )
    else:
        results.append(_step("patch:compose", "skip", "compose already contains business_api service"))

    if plan["kong_changed"]:
        _upload_text(values, str(plan["kong_new"]), kong_path)
        results.append(
            _step(
                "patch:kong",
                "pass",
                f"updated kong route; rollback copy {preserved['kong_backup']}",
            )
        )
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
    return results, rollback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--target", choices=("staging", "prod"), default="prod")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--cutover-run-id", default="")
    parser.add_argument("--operator-identity", default="")
    parser.add_argument("--public-8443-reopen-evidence", type=Path, default=None)
    parser.add_argument("--rollback-evidence-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    rollback_binding: tuple[str, str, Path, Path, dict[str, Any]] | None = None
    if args.apply:
        cutover_run_id = args.cutover_run_id or values.get("PHASE9_CUTOVER_RUN_ID", "")
        operator_identity = args.operator_identity or values.get(
            "PHASE9_OPERATOR_IDENTITY", ""
        )
        raw_reopen = args.public_8443_reopen_evidence or (
            Path(values["PHASE9_PUBLIC_8443_REOPEN_EVIDENCE"])
            if values.get("PHASE9_PUBLIC_8443_REOPEN_EVIDENCE")
            else None
        )
        raw_rollback = args.rollback_evidence_out or (
            Path(values["PHASE9_BUSINESS_API_ROLLBACK_EVIDENCE_OUT"])
            if values.get("PHASE9_BUSINESS_API_ROLLBACK_EVIDENCE_OUT")
            else None
        )
        rollback_binding = _validate_apply_rollback_inputs(
            cutover_run_id=cutover_run_id,
            operator_identity=operator_identity,
            public_8443_reopen_evidence=raw_reopen,
            rollback_evidence_out=raw_rollback,
        )
        if args.json_out and args.json_out.expanduser().resolve() == rollback_binding[3]:
            raise ValueError(
                "--json-out and --rollback-evidence-out must be different files"
            )
        _ensure_apply_inputs(values, target=args.target)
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

    rollback_report: dict[str, Any] | None = None
    if args.apply:
        assert rollback_binding is not None
        run_id, operator, reopen_path, rollback_path, _ = rollback_binding
        applied_steps, rollback_payload = apply_plan(
            values,
            plan,
            cutover_run_id=run_id,
            operator_identity=operator,
            public_8443_reopen_evidence=reopen_path,
            rollback_evidence_out=rollback_path,
        )
        steps.extend(applied_steps)
        rollback_report = {
            "schema": rollback_payload["schema"],
            "ready": rollback_payload["ready"],
            "path": str(rollback_path),
            "sha256": _sha256_file(rollback_path),
        }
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
        "rollback_evidence": rollback_report,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

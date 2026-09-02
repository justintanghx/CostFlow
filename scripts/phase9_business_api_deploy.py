"""Prepare or apply the Phase 9 business_api server deployment.

This script is intentionally conservative:

- default mode is read-only dry-run
- `--apply` is refused until the target DB DSN is available
- every remote file mutation is backed up first
- verification runs after patching, before any container restart
"""

from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import json
import re
import shlex
import subprocess
import tempfile
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env
from production_deploy_gate import clean_image_ids, load_production_deploy_gate
from release_promotion_manifest import (
    _normalized_release_binding,
    load_promotion_manifest,
)

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_SNIPPET = ROOT / "business_api" / "docker-compose.snippet.yml"
KONG_SNIPPET = ROOT / "business_api" / "kong-route.snippet.yml"
LOCAL_BUSINESS_API_DIR = ROOT / "business_api"
NGINX_FORWARDING_SNIPPET = ROOT / "business_api" / "nginx-forwarded-client-ip.snippet.conf"
REMOTE_ENV_FILE = ".env"
PRODUCTION_TRUSTED_PROXY_IP = "172.18.0.3"
PRODUCTION_NGINX_SITE_PATH = "/etc/nginx/sites-enabled/costflowx.conf"
TRUSTED_PROXY_ROLLBACK_OVERLAY = (
    "services:\n"
    "  business_api:\n"
    "    environment:\n"
    f'      BUSINESS_API_TRUSTED_PROXY_IPS: "{PRODUCTION_TRUSTED_PROXY_IP}"\n'
)
BUSINESS_API_ENV_DEFAULTS = {
    "MIN_CLIENT_VERSION": "2.2.1",
    "BUSINESS_API_ENABLE_DOCS": "0",
    "BUSINESS_API_MAX_REQUEST_BODY_BYTES": "1048576",
    "BUSINESS_API_LOGIN_FAILURE_LIMIT": "5",
    "BUSINESS_API_LOGIN_LOCKOUT_SECONDS": "900",
    "BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS": "3600",
    "BUSINESS_API_TRUSTED_PROXY_IPS": PRODUCTION_TRUSTED_PROXY_IP,
    "DIAGNOSTICS_RETENTION_DAYS": "180",
    "AUDIT_RETENTION_DAYS": "3650",
}
ROLLBACK_SCHEMA = "costflow.business_api_deploy_rollback.v1"
DEPLOY_PLAN_SCHEMA = "costflow.business_api_deploy_plan.v2"
RELEASE_EVIDENCE_SCHEMA = "costflow.release_evidence.v1"
DEPLOYED_SOURCE_EVIDENCE_TYPE = "deployed_source"
PUBLIC_REOPEN_SCHEMA = "costflow.public_8443_reopen_plan.v1"
PUBLIC_REOPEN_VALIDATION_SCHEMA = "costflow.public_8443_reopen_validation.v1"
MIN_CLIENT_FLOOR_SCHEMA = "costflow.min_client_floor_promotion.v1"
FEED_PROMOTION_READBACK_SCHEMA = "costflow.feed_promotion_readback.v1"
PRODUCTION_PREWRITE_BACKUP_SCHEMA = "costflow.production_prewrite_backup.v1"
MIGRATION_PATHS = (
    ("042", ROOT / "business_api" / "sql" / "042_ramp_identity_v2.sql"),
    ("043", ROOT / "business_api" / "sql" / "043_phase7_read_plan_indexes.sql"),
    (
        "044",
        ROOT / "business_api" / "sql" / "044_source_projection_coverage_backfill.sql",
    ),
)
_PRODUCTION_BACKUP_COMPONENTS = frozenset(
    {
        "database",
        "source_image",
        "environment",
        "compose",
        "kong",
        "feed",
        "provider_firewall",
    }
)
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
_RELEASE_BINDING_REMOTE_NAME = ".costflow-release-source.json"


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


def _clean_git_oid(value: object, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != 40 or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError(f"{field} must be a 40-character Git object id")
    return clean


def _git_output(args: list[str]) -> str:
    completed = _run(["git", *args])
    if completed.returncode != 0:
        raise RuntimeError(
            (completed.stderr or completed.stdout or "").strip() or f"git {' '.join(args)} failed"
        )
    return (completed.stdout or "").strip()


def _validate_release_source_binding(
    *,
    expected_commit: object,
    expected_tree: object,
    source_archive: Path | None,
    expected_source_archive_sha256: object,
    business_scenario: Path | None,
    git_output: Callable[[list[str]], str] = _git_output,
) -> dict[str, Any]:
    commit = _clean_git_oid(expected_commit, field="expected_commit")
    tree = _clean_git_oid(expected_tree, field="expected_tree")
    archive_sha256 = _clean_sha256(
        expected_source_archive_sha256,
        field="expected_source_archive_sha256",
    )
    if source_archive is None:
        raise SystemExit("--source-archive is required with --apply")
    if business_scenario is None:
        raise SystemExit("--business-scenario is required with --apply")
    archive = source_archive.expanduser().resolve()
    if not archive.is_file():
        raise ValueError(f"source archive is missing: {archive}")
    actual_archive_sha256 = _sha256_file(archive)
    if actual_archive_sha256 != archive_sha256:
        raise ValueError("source archive SHA-256 does not match the expected release binding")
    actual_commit = _clean_git_oid(
        git_output(["rev-parse", "HEAD"]),
        field="checkout HEAD",
    )
    actual_tree = _clean_git_oid(
        git_output(["rev-parse", "HEAD^{tree}"]),
        field="checkout tree",
    )
    if actual_commit != commit or actual_tree != tree:
        raise ValueError("checkout commit/tree does not match the exact release binding")
    if git_output(["status", "--porcelain"]):
        raise ValueError("release deployment requires a clean exact-H checkout")
    try:
        scenario = json.loads(business_scenario.resolve().read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"BUSINESS scenario is unreadable: {exc}") from exc
    binding = _normalized_release_binding(
        scenario.get("release_identity") if isinstance(scenario, dict) else None,
        label="deployment BUSINESS scenario release_identity",
        require_archive_file=True,
    )
    if (
        binding["commit"] != commit
        or binding["tree"] != tree
        or Path(binding["source_archive_path"]).resolve() != archive
        or binding["source_archive_sha256"] != archive_sha256
    ):
        raise ValueError("BUSINESS scenario does not match the exact deployment source")
    return binding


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
                raise ValueError(f"public 8443 {operation_name} operation shape is invalid")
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
                raise ValueError(f"public 8443 {operation_name} operation is not bound to TCP/8443")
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
    if (
        not isinstance(validation, dict)
        or validation.get("schema") != PUBLIC_REOPEN_VALIDATION_SCHEMA
    ):
        raise ValueError("public 8443 reopen validation schema is invalid")
    if validation.get("mode") != "provider_read_only" or validation.get("exit_code") != 0:
        raise ValueError(
            "public 8443 reopen validation did not pass provider read-only verification"
        )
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


def _run(
    cmd: list[str], *, text: bool = True, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        timeout=timeout,
    )


def _ssh(
    values: dict[str, str], remote_cmd: str, *, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    return _run([*_ssh_base(values), remote_cmd], timeout=timeout)


def _docker_cmd(cmd: str) -> str:
    return f"(docker {cmd} 2>/dev/null || sudo -n docker {cmd})"


def _trusted_proxy_topology_command(compose_command: str) -> str:
    """Fail closed unless ingress and Compose preserve client-IP authority."""

    expected = shlex.quote(PRODUCTION_TRUSTED_PROXY_IP)
    compose_proxy_check = shlex.quote(
        "import json,sys;"
        "services=json.load(sys.stdin).get('services') or {};"
        "service=services.get('business_api') or {};"
        "environment=service.get('environment') or {};"
        "value=(environment.get('BUSINESS_API_TRUSTED_PROXY_IPS') "
        "if isinstance(environment,dict) else None);"
        "raise SystemExit(0 if value==sys.argv[1] else 1)"
    )
    compose_config = _docker_cmd(f"{compose_command} config --format json")
    kong_id = _docker_cmd(f"{compose_command} ps -q kong")
    inspect_ips = _docker_cmd(
        "inspect --format "
        + shlex.quote("{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}")
        + ' "$kong_id"'
    )
    nginx_path = shlex.quote(PRODUCTION_NGINX_SITE_PATH)
    exact_xff = shlex.quote(
        r"^[[:space:]]*proxy_set_header[[:space:]]+X-Forwarded-For"
        r"[[:space:]]+\$remote_addr;[[:space:]]*$"
    )
    any_xff = shlex.quote(
        r"^[[:space:]]*proxy_set_header[[:space:]]+X-Forwarded-For"
        r"[[:space:]]+[^;]+;[[:space:]]*$"
    )
    appended_xff = shlex.quote(
        r"^[[:space:]]*proxy_set_header[[:space:]]+X-Forwarded-For"
        r"[[:space:]]+\$proxy_add_x_forwarded_for;[[:space:]]*$"
    )
    return (
        "(set -eu; "
        f"test -f {nginx_path}; "
        f"all_xff_count=$(grep -Ec {any_xff} {nginx_path} || true); "
        'test "$all_xff_count" -gt 0; '
        f"exact_xff_count=$(grep -Ec {exact_xff} {nginx_path} || true); "
        'test "$exact_xff_count" -eq "$all_xff_count"; '
        f"appended_xff_count=$(grep -Ec {appended_xff} {nginx_path} || true); "
        'test "$appended_xff_count" -eq 0; '
        "(sudo -n nginx -t >/dev/null 2>&1 || nginx -t >/dev/null 2>&1); "
        f"{compose_config} | python3 -c {compose_proxy_check} {expected}; "
        f'kong_id=$( {kong_id} ); test -n "$kong_id"; '
        f"{inspect_ips} | grep -Fx {expected} >/dev/null; "
        "printf 'trusted-proxy-ready\\n')"
    )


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
        raise RuntimeError(
            (completed.stderr or completed.stdout or "").strip() or f"cannot read {remote_path}"
        )
    return completed.stdout


def _copy_remote_file(values: dict[str, str], source: str, dest: str) -> None:
    completed = _ssh(values, f"cp {shlex.quote(source)} {shlex.quote(dest)}")
    if completed.returncode != 0:
        raise RuntimeError(
            (completed.stderr or completed.stdout or "").strip() or f"cannot copy {source}"
        )


def _upload_text(values: dict[str, str], text: str, remote_path: str) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, newline="\n") as handle:
        temp_path = Path(handle.name)
        handle.write(text)
    try:
        target = f"{values['PHASE9_SSH_USER']}@{values['PHASE9_SSH_HOST']}:{remote_path}"
        completed = _run([*_scp_base(values), str(temp_path), target], timeout=120)
        if completed.returncode != 0:
            raise RuntimeError(
                (completed.stderr or completed.stdout or "").strip()
                or f"cannot upload {remote_path}"
            )
    finally:
        temp_path.unlink(missing_ok=True)


def _single_env_value(text: str, key: str) -> str:
    values = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            values.append(value.strip())
    if len(values) != 1:
        raise RuntimeError(f"remote {key} must occur exactly once")
    return values[0]


def _load_feed_promotion_binding(
    *,
    prepared_manifest_path: Path,
    feed_promotion_readback_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    prepared_path = prepared_manifest_path.resolve()
    receipt_path = feed_promotion_readback_path.resolve()
    if not prepared_path.is_file() or not receipt_path.is_file():
        raise ValueError("prepared manifest and feed promotion readback must exist")
    prepared = load_promotion_manifest(prepared_path)
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("feed promotion readback is unreadable") from exc
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != FEED_PROMOTION_READBACK_SCHEMA
        or receipt.get("release_version") != "2.2.2"
        or receipt.get("ready") is not True
        or receipt.get("feed_published_last") is not True
        or receipt.get("binding") != prepared.get("binding")
    ):
        raise ValueError("feed promotion readback is not exact-H ready")
    feed = receipt.get("feed_readback")
    feed = feed if isinstance(feed, dict) else {}
    prepared_feed = next(
        (
            row
            for row in prepared.get("assets", [])
            if isinstance(row, dict) and row.get("role") == "feed"
        ),
        None,
    )
    if (
        prepared_feed is None
        or feed.get("release_version") != "2.2.2"
        or feed.get("cache_bypassed") is not True
        or feed.get("download_ready") is not True
        or int(feed.get("size") or -1) != int(prepared_feed.get("size") or -2)
        or str(feed.get("sha256") or "").strip().lower()
        != str(prepared_feed.get("sha256") or "").strip().lower()
    ):
        raise ValueError("feed promotion readback does not bind the prepared feed")
    try:
        verified_at = datetime.fromisoformat(str(feed.get("verified_at") or ""))
    except ValueError as exc:
        raise ValueError("feed promotion readback timestamp is invalid") from exc
    if verified_at.tzinfo is None:
        raise ValueError("feed promotion readback timestamp has no timezone")
    return prepared, receipt


def _read_public_min_client_version(base_url: str) -> str:
    clean_base = str(base_url or "").strip().rstrip("/")
    if clean_base != "https://api.costflowx.com/business-api":
        raise ValueError("MIN_CLIENT_VERSION readback requires the production Business API URL")
    request = urllib.request.Request(
        f"{clean_base}/meta/version",
        headers={"Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - exact public readback is a release hard gate
        raise RuntimeError("public Business API version readback failed") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("public Business API version readback is not an object")
    return str(payload.get("min_client_version") or "").strip()


def promote_min_client_floor(
    values: dict[str, str],
    *,
    prepared_manifest_path: Path,
    feed_promotion_readback_path: Path,
    operator_identity: str,
    business_api_base_url: str,
    production_deploy_gate: Mapping[str, Any],
    expected_business_image_id: str,
    read_remote: Callable[[dict[str, str], str], str] = _read_remote_text,
    copy_remote: Callable[[dict[str, str], str, str], None] = _copy_remote_file,
    upload_remote: Callable[[dict[str, str], str, str], None] = _upload_text,
    run_ssh: Callable[..., subprocess.CompletedProcess[str]] = _ssh,
    public_readback: Callable[[str], str] = _read_public_min_client_version,
) -> dict[str, Any]:
    """Raise the production floor only after immutable no-cache feed readback.

    This deliberately performs no deploy, migration, or source synchronization.
    It changes one existing environment key, recreates only ``business_api``,
    and rolls the prior environment back if either container or public readback
    fails.
    """

    operator = str(operator_identity or "").strip()
    if not operator:
        raise ValueError("MIN_CLIENT_VERSION promotion requires operator identity")
    approved_image = _clean_image_id(
        expected_business_image_id, field="expected business image"
    )
    if approved_image not in production_deploy_gate["images"]["current"]:
        raise ValueError("business image is not in the approved current image set")
    image_reference = _immutable_business_image_reference(values)
    image_check = run_ssh(
        values,
        _docker_cmd(
            "image inspect --format '{{.Id}}' " + shlex.quote(image_reference)
        ),
        timeout=120,
    )
    image_rows = [
        row.strip().lower() for row in image_check.stdout.splitlines() if row.strip()
    ]
    if image_check.returncode != 0 or image_rows != [approved_image]:
        raise RuntimeError("prebuilt business image does not match the approved image")
    prepared, feed_receipt = _load_feed_promotion_binding(
        prepared_manifest_path=prepared_manifest_path,
        feed_promotion_readback_path=feed_promotion_readback_path,
    )
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    if not server_dir or not compose_file:
        raise RuntimeError("production compose identity is incomplete")
    env_path = f"{server_dir}/{REMOTE_ENV_FILE}"
    original_env = read_remote(values, env_path)
    remote_image_reference = _single_env_value(original_env, "COSTFLOW_BUSINESS_IMAGE")
    if remote_image_reference != image_reference:
        raise RuntimeError("remote compose image reference does not match the approved image")
    before = _single_env_value(original_env, "MIN_CLIENT_VERSION")
    if before != "2.2.1":
        raise RuntimeError(
            f"remote MIN_CLIENT_VERSION must be 2.2.1 before one-time promotion, got {before!r}"
        )
    promoted_env = _upsert_env_lines(
        original_env,
        {
            "MIN_CLIENT_VERSION": "2.2.2",
            "BUSINESS_API_TRUSTED_PROXY_IPS": PRODUCTION_TRUSTED_PROXY_IP,
        },
    )
    feed_sha = _sha256_file(feed_promotion_readback_path.resolve())
    backup_path = f"{env_path}.min-client-2.2.1-{feed_sha[:12]}.bak"
    command_receipts: list[dict[str, Any]] = []

    def remote(stage: str, command: str, *, timeout: int = 180) -> str:
        completed = run_ssh(values, command, timeout=timeout)
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        command_receipts.append(
            {
                "stage": stage,
                "command_sha256": _text_sha256(command),
                "exit_code": completed.returncode,
                "stdout_bytes": len(stdout.encode("utf-8")),
                "stdout_sha256": _text_sha256(stdout),
                "stderr_bytes": len(stderr.encode("utf-8")),
                "stderr_sha256": _text_sha256(stderr),
            }
        )
        if completed.returncode != 0:
            raise RuntimeError(f"{stage} failed with rc={completed.returncode}")
        return stdout.strip()

    compose = f"compose -f {shlex.quote(compose_file)}"
    prefix = f"cd {shlex.quote(server_dir)} && "
    if (
        remote(
            "min-client:trusted-proxy-preflight",
            prefix + _trusted_proxy_topology_command(compose),
        )
        != "trusted-proxy-ready"
    ):
        raise RuntimeError("trusted proxy topology preflight did not reach ready")
    copy_remote(values, env_path, backup_path)
    restart = (
        f"{prefix}"
        f"{_docker_cmd(f'{compose} up -d --no-deps --no-build --pull never --force-recreate business_api')}"
    )
    changed = False
    try:
        upload_remote(values, promoted_env, env_path)
        changed = True
        remote("min-client:restart", restart, timeout=600)
        runtime_stdout = remote(
            "min-client:runtime-readback",
            (
                f"{prefix}"
                f"cid=$( {_docker_cmd(f'{compose} ps -q business_api')} ); "
                'test -n "$cid" && '
                + _docker_cmd("inspect --format '{{json .}}' \"$cid\"")
            ),
        )
        try:
            runtime_payload = json.loads(runtime_stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("business_api runtime readback is invalid") from exc
        state = runtime_payload.get("State") if isinstance(runtime_payload, dict) else {}
        runtime_image = (
            str(runtime_payload.get("Image") or "").strip().lower()
            if isinstance(runtime_payload, dict)
            else ""
        )
        host_config = (
            runtime_payload.get("HostConfig") if isinstance(runtime_payload, dict) else {}
        )
        log_config = host_config.get("LogConfig") if isinstance(host_config, dict) else {}
        log_options = log_config.get("Config") if isinstance(log_config, dict) else {}
        if (
            runtime_image != approved_image
            or not isinstance(state, dict)
            or state.get("Running") is not True
            or not isinstance(log_config, dict)
            or log_config.get("Type") != "json-file"
            or not isinstance(log_options, dict)
            or log_options.get("max-size") != "10m"
            or str(log_options.get("max-file")) != "3"
        ):
            raise RuntimeError("business_api image or log rotation readback mismatch")
        remote_env = read_remote(values, env_path)
        env_readback = _single_env_value(remote_env, "MIN_CLIENT_VERSION")
        container_readback = remote(
            "min-client:container-readback",
            (
                f"{prefix}"
                f"{_docker_cmd(f'{compose} exec -T business_api printenv MIN_CLIENT_VERSION')}"
            ),
        )
        trusted_proxy_readback = remote(
            "min-client:trusted-proxy-readback",
            (
                f"{prefix}"
                f"{_docker_cmd(f'{compose} exec -T business_api printenv BUSINESS_API_TRUSTED_PROXY_IPS')}"
            ),
        )
        trusted_proxy_postcheck = remote(
            "min-client:trusted-proxy-postcheck",
            prefix + _trusted_proxy_topology_command(compose),
        )
        api_readback = public_readback(business_api_base_url)
        if {
            "remote_env": env_readback,
            "container": container_readback,
            "business_api": api_readback,
            "trusted_proxy": trusted_proxy_readback,
            "trusted_proxy_postcheck": trusted_proxy_postcheck,
        } != {
            "remote_env": "2.2.2",
            "container": "2.2.2",
            "business_api": "2.2.2",
            "trusted_proxy": PRODUCTION_TRUSTED_PROXY_IP,
            "trusted_proxy_postcheck": "trusted-proxy-ready",
        }:
            raise RuntimeError("MIN_CLIENT_VERSION readback mismatch after restart")
    except Exception:
        if changed:
            rollback_errors: list[str] = []
            try:
                upload_remote(values, original_env, env_path)
            except Exception:  # noqa: BLE001 - preserve both rollback failures without secrets
                rollback_errors.append("env_restore_failed")
            try:
                remote("min-client:rollback-restart", restart, timeout=600)
            except Exception:  # noqa: BLE001
                rollback_errors.append("service_restart_failed")
            try:
                rollback_proxy = remote(
                    "min-client:rollback-trusted-proxy-readback",
                    (
                        f"{prefix}"
                        f"{_docker_cmd(f'{compose} exec -T business_api printenv BUSINESS_API_TRUSTED_PROXY_IPS')}"
                    ),
                )
                if rollback_proxy != PRODUCTION_TRUSTED_PROXY_IP:
                    rollback_errors.append("trusted_proxy_restore_failed")
            except Exception:  # noqa: BLE001
                rollback_errors.append("trusted_proxy_restore_failed")
            try:
                rollback_boundary = remote(
                    "min-client:rollback-trusted-proxy-postcheck",
                    prefix + _trusted_proxy_topology_command(compose),
                )
                if rollback_boundary != "trusted-proxy-ready":
                    rollback_errors.append("trusted_proxy_boundary_restore_failed")
            except Exception:  # noqa: BLE001
                rollback_errors.append("trusted_proxy_boundary_restore_failed")
            if rollback_errors:
                raise RuntimeError(
                    "MIN_CLIENT_VERSION promotion failed and rollback was incomplete: "
                    + ",".join(rollback_errors)
                ) from None
        raise
    changed_at = datetime.now(UTC).isoformat()
    return {
        "schema": MIN_CLIENT_FLOOR_SCHEMA,
        "release_version": "2.2.2",
        "ready": True,
        "binding": dict(prepared["binding"]),
        "operator_identity": operator,
        "changed_at": changed_at,
        "feed_promotion_readback": {
            "path": str(feed_promotion_readback_path.resolve()),
            "size": feed_promotion_readback_path.resolve().stat().st_size,
            "sha256": feed_sha,
        },
        "feed_readback": dict(feed_receipt["feed_readback"]),
        "production_deploy_gate": {
            "sha256": production_deploy_gate["sha256"],
            "captured_at": production_deploy_gate["captured_at"],
        },
        "min_client_floor": {
            "before": "2.2.1",
            "requested": "2.2.2",
            "remote_env_readback": "2.2.2",
            "business_api_readback": "2.2.2",
            "trusted_proxy_verified": True,
            "changed_after_feed_readback": True,
            "service_restart_readback": True,
        },
        "container_env_readback": "2.2.2",
        "rollback": {
            "remote_backup_path": backup_path,
            "prior_env_sha256": _text_sha256(original_env),
        },
        "command_receipts": command_receipts,
    }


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
        raise RuntimeError(
            (ssh_proc.stderr or ssh_proc.stdout or "").strip()
            or "cannot sync business_api directory"
        )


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


_MANAGED_PRODUCTION_SERVICES = (
    "business_api",
    "projection_job_executor",
    "diagnostics_retention",
)
_PREBUILT_IMAGE_LINE = (
    '    image: "${COSTFLOW_BUSINESS_IMAGE:?COSTFLOW_BUSINESS_IMAGE is required}"\n'
)
_ROTATED_LOGGING_BLOCK = (
    '    logging:\n      driver: json-file\n      options: {max-size: "10m", max-file: "3"}\n'
)


def _compose_service_span(text: str, service: str) -> tuple[int, int] | None:
    match = re.search(rf"(?m)^  {re.escape(service)}:\s*$", text)
    if not match:
        return None
    next_service = re.search(r"(?m)^  [A-Za-z0-9_.-]+:\s*$", text[match.end() :])
    end = match.end() + next_service.start() if next_service else len(text)
    return match.start(), end


def _without_service_key(block: str, key: str) -> str:
    lines = block.splitlines(keepends=True)
    output: list[str] = []
    index = 0
    marker = f"    {key}:"
    while index < len(lines):
        line = lines[index]
        if not line.startswith(marker):
            output.append(line)
            index += 1
            continue
        index += 1
        while index < len(lines):
            candidate = lines[index]
            if re.match(r"^    [A-Za-z0-9_.-]+:\s*", candidate):
                break
            if candidate.startswith("      ") or not candidate.strip():
                index += 1
                continue
            break
    return "".join(output)


def _prebuilt_service_block(block: str) -> str:
    block = _without_service_key(block, "build")
    block = _without_service_key(block, "logging")
    image_matches = list(re.finditer(r"(?m)^    image:\s*.*$", block))
    if len(image_matches) > 1:
        raise RuntimeError("managed compose service has duplicate image keys")
    if image_matches:
        match = image_matches[0]
        block = block[: match.start()] + _PREBUILT_IMAGE_LINE.rstrip("\n") + block[match.end() :]
    else:
        header_end = block.find("\n") + 1
        block = block[:header_end] + _PREBUILT_IMAGE_LINE + block[header_end:]
    return block.rstrip() + "\n" + _ROTATED_LOGGING_BLOCK + "\n"


def _business_environment_block(block: str) -> str:
    required_environment = (
        ("BUSINESS_API_TRUSTED_PROXY_IPS", '"${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"'),
        ("DIAGNOSTICS_RETENTION_DAYS", '"${DIAGNOSTICS_RETENTION_DAYS:-180}"'),
        ("AUDIT_RETENTION_DAYS", '"${AUDIT_RETENTION_DAYS:-3650}"'),
    )
    additions: list[str] = []
    for key, rendered in required_environment:
        expected_line = f"      {key}: {rendered}"
        matches = list(re.finditer(rf"(?m)^      {re.escape(key)}:\s*.*$", block))
        if len(matches) > 1:
            raise RuntimeError(f"business_api compose has duplicate environment key: {key}")
        if not matches:
            additions.append(expected_line)
        elif key == "BUSINESS_API_TRUSTED_PROXY_IPS":
            match = matches[0]
            block = block[: match.start()] + expected_line + block[match.end() :]
    marker = "    environment:\n"
    if additions and marker in block:
        block = block.replace(marker, marker + "\n".join(additions) + "\n", 1)
    elif additions:
        header_end = block.find("\n") + 1
        block = block[:header_end] + marker + "\n".join(additions) + "\n" + block[header_end:]
    return block


def _compose_patched(text: str) -> str:
    snippet = COMPOSE_SNIPPET.read_text(encoding="utf-8").rstrip() + "\n"
    if _compose_service_span(text, "business_api") is None:
        return _inject_before_marker(text, snippet, marker="\n  studio:")
    patched = text
    for service in _MANAGED_PRODUCTION_SERVICES:
        span = _compose_service_span(patched, service)
        if span is None:
            snippet_span = _compose_service_span(snippet, service)
            if snippet_span is None:
                raise RuntimeError(f"compose snippet is missing managed service: {service}")
            block = snippet[snippet_span[0] : snippet_span[1]]
            block = _prebuilt_service_block(block)
            if service == "business_api":
                block = _business_environment_block(block)
            patched = _inject_before_marker(patched, block, marker="\n  studio:")
            continue
        start, end = span
        block = _prebuilt_service_block(patched[start:end])
        if service == "business_api":
            block = _business_environment_block(block)
        patched = patched[:start] + block + patched[end:]
    return patched


def _kong_patched(text: str) -> str:
    snippet = KONG_SNIPPET.read_text(encoding="utf-8").rstrip() + "\n"
    marker = "  - name: costflow-business-api"
    if marker in text:
        start = text.index(marker)
        next_service = text.find("\n  - name: ", start + len(marker))
        next_comment = text.find("\n  ## ", start + len(marker))
        candidates = [index for index in (next_service, next_comment) if index >= 0]
        end = min(candidates) + 1 if candidates else len(text)
        block = text[start:end]
        if "\n    routes:" not in block:
            return text[:start] + snippet + text[end:]

        def upsert(line_key: str, rendered: str, before: str) -> None:
            nonlocal block
            pattern = rf"(?m)^\s+{re.escape(line_key)}:.*$"
            if re.search(pattern, block):
                block = re.sub(pattern, rendered, block, count=1)
                return
            block = block.replace(before, rendered + "\n" + before, 1)

        upsert("connect_timeout", "    connect_timeout: 60000", "    routes:")
        upsert("read_timeout", "    read_timeout: 900000", "    routes:")
        upsert("write_timeout", "    write_timeout: 900000", "    routes:")
        upsert(
            "request_buffering",
            "        request_buffering: false",
            "        paths:",
        )
        upsert(
            "response_buffering",
            "        response_buffering: false",
            "        paths:",
        )
        return text[:start] + block + text[end:]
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
    image = (values.get("PHASE9_COSTFLOW_BUSINESS_IMAGE") or "").strip()
    if image:
        updates["COSTFLOW_BUSINESS_IMAGE"] = image
    updates.update(BUSINESS_API_ENV_DEFAULTS)
    return updates


def _mask_sensitive_diff(diff: str, updates: dict[str, str]) -> str:
    masked = diff
    for key, value in updates.items():
        upper_key = key.upper()
        if (
            any(marker in upper_key for marker in ("DSN", "PASSWORD", "SECRET", "KEY", "TOKEN"))
            and value
        ):
            masked = masked.replace(str(value), "***")
    sensitive_line = re.compile(
        r"^([+-])([A-Z0-9_]*(?:DSN|PASSWORD|SECRET|KEY|TOKEN)[A-Z0-9_]*=).*$", re.MULTILINE
    )
    return sensitive_line.sub(r"\1\2***", masked)


def _ensure_apply_inputs(values: dict[str, str], *, target: str) -> None:
    dsn = _target_dsn(values, target=target)
    if not dsn:
        raise RuntimeError(f"{target} DB DSN is missing; refusing to apply deploy changes")
    if target == "prod":
        _immutable_business_image_reference(values)


def _immutable_business_image_reference(values: Mapping[str, str]) -> str:
    reference = str(values.get("PHASE9_COSTFLOW_BUSINESS_IMAGE") or "").strip()
    if not reference or not (
        re.fullmatch(r"sha256:[0-9a-f]{64}", reference)
        or re.fullmatch(r"[A-Za-z0-9._/-]+@sha256:[0-9a-f]{64}", reference)
    ):
        raise RuntimeError(
            "PHASE9_COSTFLOW_BUSINESS_IMAGE must be an immutable sha256 image reference"
        )
    return reference


def _clean_image_id(value: object, *, field: str) -> str:
    return next(iter(clean_image_ids([str(value or "")], field=field)))


def _verify_prebuilt_business_image(
    values: dict[str, str], *, image_reference: str, expected_image_id: str
) -> dict[str, str]:
    completed = _ssh(
        values,
        _docker_cmd("image inspect --format '{{.Id}}' " + shlex.quote(image_reference)),
        timeout=120,
    )
    if completed.returncode != 0:
        raise RuntimeError("prebuilt business image is missing from production")
    rows = [row.strip().lower() for row in completed.stdout.splitlines() if row.strip()]
    expected = _clean_image_id(expected_image_id, field="expected business image")
    if rows != [expected]:
        raise RuntimeError("prebuilt business image reference resolves to the wrong image")
    return {"reference": image_reference, "image_id": expected}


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
        raise ValueError(f"refusing to overwrite immutable rollback evidence: {rollback_path}")
    reopen = _load_public_reopen_evidence(reopen_path)
    return run_id, operator, reopen_path, rollback_path, reopen


def _load_production_prewrite_backup(
    path: Path | None,
    *,
    expected_binding: Mapping[str, Any],
) -> dict[str, Any]:
    if path is None:
        raise SystemExit("--production-backup-evidence is required with --apply")
    resolved = path.expanduser().resolve()
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("production pre-write backup evidence is unreadable") from exc
    if not isinstance(payload, dict):
        raise ValueError("production pre-write backup evidence must be an object")
    binding = _normalized_release_binding(
        payload.get("binding"),
        label="production pre-write backup binding",
        require_archive_file=True,
    )
    if binding != dict(expected_binding):
        raise ValueError("production pre-write backup release binding mismatch")
    backups = payload.get("backups")
    backups = backups if isinstance(backups, dict) else {}
    if set(backups) != _PRODUCTION_BACKUP_COMPONENTS:
        raise ValueError(
            "production pre-write backups must exactly cover "
            "database/source-image/env/compose/Kong/feed/provider-firewall"
        )
    normalized: dict[str, dict[str, Any]] = {}
    for name in sorted(_PRODUCTION_BACKUP_COMPONENTS):
        item = backups.get(name)
        if not isinstance(item, dict) or set(item) != {
            "reference",
            "bytes",
            "sha256",
            "readback_verified",
        }:
            raise ValueError(f"production pre-write backup is incomplete: {name}")
        reference = str(item.get("reference") or "").strip()
        size = item.get("bytes")
        digest = _clean_sha256(
            item.get("sha256"),
            field=f"production pre-write backup {name}",
        )
        if (
            not reference
            or any(token in reference.casefold() for token in _SENSITIVE_OPERATION_TOKENS)
            or type(size) is not int
            or size <= 0
            or item.get("readback_verified") is not True
        ):
            raise ValueError(f"production pre-write backup is incomplete: {name}")
        normalized[name] = {
            "reference": reference,
            "bytes": size,
            "sha256": digest,
            "readback_verified": True,
        }
    production_identity = _clean_sha256(
        payload.get("production_identity_sha256"),
        field="production pre-write production identity",
    )
    captured_at_text = str(payload.get("captured_at") or "")
    try:
        captured_at = datetime.fromisoformat(captured_at_text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("production pre-write backup captured_at is invalid") from exc
    if (
        payload.get("schema") != PRODUCTION_PREWRITE_BACKUP_SCHEMA
        or payload.get("release_version") != "2.2.2"
        or payload.get("ready") is not True
        or captured_at.tzinfo is None
    ):
        raise ValueError("production pre-write backup evidence is not ready")
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256_file(resolved),
        "production_identity_sha256": production_identity,
        "binding": binding,
        "backups": normalized,
    }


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
    ensure_absent = " && ".join(f"test ! -e {shlex.quote(path)}" for path in protected_paths)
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
    rollback_business_image_id: str,
    generated_at: datetime,
) -> dict[str, Any]:
    server_dir = str(plan["server_dir"]).rstrip("/")
    source_archive = str(preserved["source_archive"])
    source_sha256 = str(preserved["source_sha256"])
    failed_source = f"{server_dir}/.costflow-rollback/business_api.failed-{preserved['timestamp']}"
    trusted_proxy_overlay = f"{preserved['root']}/trusted-proxy-security.override.yml"
    rollback_image = _clean_image_id(rollback_business_image_id, field="rollback business image")
    trusted_proxy_overlay_bytes = (
        "services:\n"
        "  business_api:\n"
        f'    image: "{rollback_image}"\n'
        "    environment:\n"
        f'      BUSINESS_API_TRUSTED_PROXY_IPS: "{PRODUCTION_TRUSTED_PROXY_IP}"\n'
        "    logging:\n"
        "      driver: json-file\n"
        '      options: {max-size: "10m", max-file: "3"}\n'
        "  projection_job_executor:\n"
        f'    image: "{rollback_image}"\n'
        "    logging:\n"
        "      driver: json-file\n"
        '      options: {max-size: "10m", max-file: "3"}\n'
        "  diagnostics_retention:\n"
        f'    image: "{rollback_image}"\n'
        "    logging:\n"
        "      driver: json-file\n"
        '      options: {max-size: "10m", max-file: "3"}\n'
    ).encode()
    trusted_proxy_overlay_sha256 = hashlib.sha256(trusted_proxy_overlay_bytes).hexdigest()
    trusted_proxy_overlay_base64 = base64.b64encode(trusted_proxy_overlay_bytes).decode("ascii")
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
        f"{shlex.quote(str(plan['kong_path']))}; "
        f"test ! -e {shlex.quote(trusted_proxy_overlay)}; "
        f"printf %s {shlex.quote(trusted_proxy_overlay_base64)} | base64 -d > "
        f"{shlex.quote(trusted_proxy_overlay)}; "
        f'test "$(sha256sum {shlex.quote(trusted_proxy_overlay)} | '
        f"awk '{{print $1}}')\" = {shlex.quote(trusted_proxy_overlay_sha256)}"
    )
    compose_file = Path(str(plan["compose_path"])).name
    rollback_compose = (
        f"compose -f {shlex.quote(compose_file)} -f {shlex.quote(trusted_proxy_overlay)}"
    )
    proxy_boundary_check = _trusted_proxy_topology_command(rollback_compose)
    restart_remote_shell = " && ".join(
        (
            "set -eu",
            f"cd {shlex.quote(server_dir)}",
            proxy_boundary_check,
            _docker_cmd(
                f"{rollback_compose} up -d --no-deps --no-build --pull never "
                "business_api projection_job_executor diagnostics_retention"
            ),
            _docker_cmd(f"{rollback_compose} restart kong"),
            proxy_boundary_check,
            (
                f'test "$( {_docker_cmd(f"{rollback_compose} exec -T business_api printenv BUSINESS_API_TRUSTED_PROXY_IPS")} )" '
                f"= {shlex.quote(PRODUCTION_TRUSTED_PROXY_IP)}"
            ),
        )
    )
    migration_contracts = _migration_contracts()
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
        "trusted_proxy_security_overlay": {
            "remote_path": trusted_proxy_overlay,
            "sha256": trusted_proxy_overlay_sha256,
            "expected_kong_ip": PRODUCTION_TRUSTED_PROXY_IP,
        },
        "database_migrations": {
            "ordered_versions": [contract["version"] for contract in migration_contracts],
            "contracts": [
                {
                    "version": contract["version"],
                    "filename": contract["filename"],
                    "raw_sha256": contract["raw_sha256"],
                    "ledger_sha256": contract["ledger_sha256"],
                }
                for contract in migration_contracts
            ],
            "rollback_authority": "commands.database_cutover_rollback",
            "reapply_authority": "phase9_business_api_deploy apply",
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


def build_offline_plan(values: dict[str, str], *, target: str) -> dict[str, Any]:
    """Describe intended deployment inputs without SSH, subprocess or network I/O."""

    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    kong_yml = (values.get("PHASE9_KONG_YML_PATH") or "").strip()
    env_updates = _deploy_env_updates(values, target=target)
    return {
        "schema": DEPLOY_PLAN_SCHEMA,
        "target": target,
        "remote_inspection_performed": False,
        "remote_mutation_performed": False,
        "server_dir_configured": bool(server_dir),
        "remote_paths": {
            "env": f"{server_dir}/{REMOTE_ENV_FILE}" if server_dir else "",
            "compose": f"{server_dir}/{compose_file}" if server_dir else "",
            "kong": f"{server_dir}/{kong_yml}" if server_dir and kong_yml else "",
        },
        "env_update_keys": sorted(env_updates),
        "local_inputs": {
            "business_api": str(LOCAL_BUSINESS_API_DIR),
            "compose_snippet": str(COMPOSE_SNIPPET),
            "kong_snippet": str(KONG_SNIPPET),
        },
    }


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


def _remote_release_binding_path(plan: dict[str, Any]) -> str:
    server_dir = str(plan["server_dir"]).rstrip("/")
    return f"{server_dir}/business_api/{_RELEASE_BINDING_REMOTE_NAME}"


def _text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _parse_deployed_services(stdout: str, *, expected_image_id: str) -> dict[str, dict[str, Any]]:
    expected = set(_MANAGED_PRODUCTION_SERVICES)
    approved_image = _clean_image_id(expected_image_id, field="expected business image")
    services: dict[str, dict[str, Any]] = {}
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError("container readback is not valid JSON") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("container readback entry must be a JSON object")
        config = payload.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else {}
        service = (
            str(labels.get("com.docker.compose.service") or "").strip()
            if isinstance(labels, dict)
            else ""
        )
        if service not in expected or service in services:
            raise RuntimeError("container readback has missing or duplicate expected services")
        state = payload.get("State")
        running = bool(state.get("Running")) if isinstance(state, dict) else False
        if not running:
            raise RuntimeError(f"deployed service is not running: {service}")
        container_id = str(payload.get("Id") or "").strip()
        image_id = str(payload.get("Image") or "").strip()
        if not container_id or image_id.lower() != approved_image:
            raise RuntimeError(f"deployed service readback is incomplete: {service}")
        host_config = payload.get("HostConfig")
        log_config = host_config.get("LogConfig") if isinstance(host_config, dict) else {}
        log_options = log_config.get("Config") if isinstance(log_config, dict) else {}
        if (
            not isinstance(log_config, dict)
            or log_config.get("Type") != "json-file"
            or not isinstance(log_options, dict)
            or log_options.get("max-size") != "10m"
            or str(log_options.get("max-file")) != "3"
        ):
            raise RuntimeError(f"deployed service log rotation is not 10m x 3: {service}")
        trusted_proxy_verified = False
        if service == "business_api":
            env_rows = config.get("Env") if isinstance(config, dict) else None
            trusted_proxy_rows = [
                str(row)
                for row in (env_rows if isinstance(env_rows, list) else [])
                if str(row).startswith("BUSINESS_API_TRUSTED_PROXY_IPS=")
            ]
            if trusted_proxy_rows != [
                f"BUSINESS_API_TRUSTED_PROXY_IPS={PRODUCTION_TRUSTED_PROXY_IP}"
            ]:
                raise RuntimeError("business_api trusted proxy environment readback is not exact")
            trusted_proxy_verified = True
        services[service] = {
            "running": True,
            "container_id_sha256": _text_sha256(container_id),
            "image_id": approved_image,
            "log_rotation": {"driver": "json-file", "max-size": "10m", "max-file": "3"},
            "trusted_proxy_verified": trusted_proxy_verified,
        }
    if set(services) != expected:
        raise RuntimeError("container readback did not cover all managed services")
    return services


def _migration_contracts() -> tuple[dict[str, str], ...]:
    contracts: list[dict[str, str]] = []
    for version, path in MIGRATION_PATHS:
        raw = path.read_bytes()
        canonical = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        contracts.append(
            {
                "version": version,
                "filename": path.name,
                "raw_sha256": hashlib.sha256(raw).hexdigest(),
                "ledger_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
                "sql": canonical,
            }
        )
    return tuple(contracts)


def _migration_apply_command(contracts: tuple[dict[str, str], ...]) -> str:
    ledger_head = """
create table if not exists public.phase9_shadow_migrations (
  migration_version text primary key,
  filename text not null,
  sha256 text not null,
  applied_at timestamptz not null default now()
);
"""
    migration_sql: list[str] = [ledger_head.strip()]
    for contract in contracts:
        version = contract["version"]
        migration_sql.extend(
            [
                contract["sql"].rstrip(),
                f"""
insert into public.phase9_shadow_migrations(migration_version, filename, sha256)
values ('{version}', '{contract["filename"]}', '{contract["ledger_sha256"]}')
on conflict(migration_version) do nothing;
do $costflow$
begin
  if not exists (
    select 1 from public.phase9_shadow_migrations
     where migration_version = '{version}'
       and filename = '{contract["filename"]}'
       and sha256 = '{contract["ledger_sha256"]}'
  ) then
    raise exception 'migration {version} ledger identity mismatch';
  end if;
end
$costflow$;
""".strip(),
            ]
        )
    transaction = "begin;\n" + "\n".join(migration_sql) + "\ncommit;\n"
    encoded = base64.b64encode(transaction.encode("utf-8")).decode("ascii")
    return (
        "set -eu; "
        f"printf %s {shlex.quote(encoded)} | base64 -d | "
        "docker exec -i supabase-db "
        "psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres"
    )


_MIGRATION_SCHEMA_TOKENS = {
    "042": {
        "source_transactions.source_form_key",
        "source_transactions.identity_version",
        "source_transactions.transaction_parent_hash",
        "source_transactions.canonical_fingerprint",
        "source_transactions.occurrence_ordinal",
        "source_transactions.raw_row_hash",
        "source_transactions.canonical_content_hash",
        "source_transactions.retirement_reason",
        "source_import_batches.source_form_key",
        "source_import_batches.file_sha256",
        "source_import_batches.raw_multiset_hash",
        "source_import_batches.canonical_multiset_hash",
        "source_import_batches.business_changed",
        "source_import_batches.receipt_status",
        "index.idx_source_import_batches_ramp_form_receipts",
        "index.idx_source_transactions_ramp_form_retirement",
        "index.uq_source_transactions_ramp_identity_v2",
    },
    "043": {
        "business_flow_projection_leaf_rows.contract_match_code",
        "business_flow_projection_leaf_rows.contract_match_section_code",
        "business_flow_projection_leaf_rows.contract_match_division_code",
        "business_vendor_resolution_rows.effective_match_key",
        "index.idx_business_flow_leaf_global_contract_row",
        "index.idx_business_flow_leaf_global_contract_code",
        "index.idx_business_flow_leaf_global_contract_section",
        "index.idx_business_flow_leaf_global_contract_division",
        "index.idx_business_flow_leaf_active_source_identity",
        "index.idx_source_transactions_active_identity",
        "index.idx_business_vendor_resolution_coverage_identity",
        "index.idx_business_vendor_resolution_effective_match",
    },
    "044": set(),
}
_MIGRATION_043_GENERATED_EXPRESSIONS = {
    "contract_match_code": (
        "COALESCE(NULLIF(btrim(recognized_cost_code), ''::text), btrim(cost_code), ''::text)"
    ),
    "contract_match_section_code": (
        "CASE WHEN array_length(string_to_array(COALESCE(NULLIF("
        "btrim(recognized_cost_code), ''::text), btrim(cost_code), ''::text), "
        "'-'::text), 1) = 3 THEN ((split_part(COALESCE(NULLIF("
        "btrim(recognized_cost_code), ''::text), btrim(cost_code), ''::text), "
        "'-'::text, 1) || '-'::text) || split_part(COALESCE(NULLIF("
        "btrim(recognized_cost_code), ''::text), btrim(cost_code), ''::text), "
        "'-'::text, 2)) || '-0000'::text ELSE ''::text END"
    ),
    "contract_match_division_code": (
        "CASE WHEN array_length(string_to_array(COALESCE(NULLIF("
        "btrim(recognized_cost_code), ''::text), btrim(cost_code), ''::text), "
        "'-'::text), 1) = 3 THEN split_part(COALESCE(NULLIF("
        "btrim(recognized_cost_code), ''::text), btrim(cost_code), ''::text), "
        "'-'::text, 1) || '-00-0000'::text ELSE ''::text END"
    ),
}
_MIGRATION_043_INDEX_DEFINITIONS = {
    "idx_business_flow_leaf_global_contract_row": (
        "CREATE INDEX idx_business_flow_leaf_global_contract_row ON "
        "business_flow_projection_leaf_rows USING btree (org_id, row_id) "
        "WHERE level = ANY (ARRAY[0, 3])"
    ),
    "idx_business_flow_leaf_global_contract_code": (
        "CREATE INDEX idx_business_flow_leaf_global_contract_code ON "
        "business_flow_projection_leaf_rows USING btree "
        "(org_id, contract_match_code, row_id) WHERE level = ANY (ARRAY[0, 3])"
    ),
    "idx_business_flow_leaf_global_contract_section": (
        "CREATE INDEX idx_business_flow_leaf_global_contract_section ON "
        "business_flow_projection_leaf_rows USING btree "
        "(org_id, contract_match_section_code, row_id) "
        "WHERE level = ANY (ARRAY[0, 3])"
    ),
    "idx_business_flow_leaf_global_contract_division": (
        "CREATE INDEX idx_business_flow_leaf_global_contract_division ON "
        "business_flow_projection_leaf_rows USING btree "
        "(org_id, contract_match_division_code, row_id) "
        "WHERE level = ANY (ARRAY[0, 3])"
    ),
    "idx_business_flow_leaf_active_source_identity": (
        "CREATE INDEX idx_business_flow_leaf_active_source_identity ON "
        "business_flow_projection_leaf_rows USING btree "
        "(org_id, source_key, record_key, output_revision DESC) "
        "WHERE is_leaf = true"
    ),
    "idx_source_transactions_active_identity": (
        "CREATE INDEX idx_source_transactions_active_identity ON "
        "source_transactions USING btree (source_key, record_key) "
        "INCLUDE (source_batch_id) WHERE COALESCE(is_deleted, 0) = 0"
    ),
    "idx_business_vendor_resolution_effective_match": (
        "CREATE INDEX idx_business_vendor_resolution_effective_match ON "
        "business_vendor_resolution_rows USING btree "
        "(org_id, effective_match_key, source_key, record_key)"
    ),
    "idx_business_vendor_resolution_coverage_identity": (
        "CREATE INDEX idx_business_vendor_resolution_coverage_identity ON "
        "business_vendor_resolution_rows USING btree "
        "(org_id, source_key, record_key) INCLUDE "
        "(source_batch_id, flow_output_revision, effective_match_key)"
    ),
}


def _normalize_pg_definition(value: object) -> str:
    return " ".join(str(value or "").split())


def _parse_migration_readback(
    *,
    ledger_stdout: str,
    schema_stdout: str,
    contracts: tuple[dict[str, str], ...],
) -> dict[str, Any]:
    observed_ledger = [
        line.strip().split("|") for line in ledger_stdout.splitlines() if line.strip()
    ]
    expected_ledger = [
        [contract["version"], contract["filename"], contract["ledger_sha256"]]
        for contract in contracts
    ]
    if observed_ledger != expected_ledger:
        raise RuntimeError("ordered migration ledger readback mismatch")
    expected_schema_tokens = set().union(
        *(_MIGRATION_SCHEMA_TOKENS[contract["version"]] for contract in contracts)
    )
    schema_lines = [line.strip() for line in schema_stdout.splitlines() if line.strip()]
    generated_prefix = "generated_definitions|"
    indexes_prefix = "index_definitions|"
    generated_lines = [
        line.removeprefix(generated_prefix)
        for line in schema_lines
        if line.startswith(generated_prefix)
    ]
    index_lines = [
        line.removeprefix(indexes_prefix)
        for line in schema_lines
        if line.startswith(indexes_prefix)
    ]
    if len(generated_lines) != 1 or len(index_lines) != 1:
        raise RuntimeError("migration 043 SQL definition readback is missing")
    try:
        generated_definitions = json.loads(generated_lines[0])
        index_definitions = json.loads(index_lines[0])
    except json.JSONDecodeError as exc:
        raise RuntimeError("migration 043 SQL definition readback is invalid") from exc
    normalized_generated = {
        str(key): _normalize_pg_definition(value) for key, value in generated_definitions.items()
    }
    normalized_indexes = {
        str(key): _normalize_pg_definition(value) for key, value in index_definitions.items()
    }
    if normalized_generated != _MIGRATION_043_GENERATED_EXPRESSIONS:
        raise RuntimeError("migration 043 generated expression identity mismatch")
    if normalized_indexes != _MIGRATION_043_INDEX_DEFINITIONS:
        raise RuntimeError("migration 043 index definition identity mismatch")
    observed = {
        line for line in schema_lines if not line.startswith((generated_prefix, indexes_prefix))
    }
    if observed != expected_schema_tokens:
        raise RuntimeError("ordered migration schema identity readback mismatch")
    return {
        "ordered_versions": [contract["version"] for contract in contracts],
        "migrations": [
            {
                "version": contract["version"],
                "filename": contract["filename"],
                "migration_raw_sha256": contract["raw_sha256"],
                "migration_ledger_sha256": contract["ledger_sha256"],
                "schema_identity_sha256": _canonical_sha256(
                    sorted(_MIGRATION_SCHEMA_TOKENS[contract["version"]])
                ),
                "schema_identity_count": len(_MIGRATION_SCHEMA_TOKENS[contract["version"]]),
            }
            for contract in contracts
        ],
        "ledger_readback_sha256": _text_sha256(ledger_stdout),
        "schema_identity_sha256": _canonical_sha256(sorted(observed)),
        "schema_identity_count": len(observed),
        "generated_expression_sha256": _canonical_sha256(normalized_generated),
        "index_definition_sha256": _canonical_sha256(normalized_indexes),
        "verified": True,
    }


def _parse_vendor_match_key_upgrade(stdout: str) -> dict[str, Any]:
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("vendor match-key upgrade receipt is not valid JSON") from exc
    coverage = payload.get("resolution_coverage") if isinstance(payload, dict) else {}
    coverage = coverage if isinstance(coverage, dict) else {}
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "costflow.vendor_match_key_upgrade.v1"
        or payload.get("algorithm") != "python.str.casefold.v1"
        or payload.get("verified") is not True
        or int(payload.get("remaining_null_count") or 0) != 0
        or int(payload.get("mismatch_count") or 0) != 0
        or int(payload.get("verified_row_count") or 0) < 0
        or coverage.get("authority") != "active_leaf_source_identity"
        or coverage.get("verified") is not True
        or not {
            "active_identity_count",
            "current_resolution_count",
            "missing_resolution_count",
            "duplicate_resolution_count",
            "stale_batch_count",
            "stale_revision_count",
            "missing_match_key_count",
        }.issubset(coverage)
        or int(coverage.get("active_identity_count") or 0) < 0
        or int(coverage.get("active_identity_count") or 0)
        != int(coverage.get("current_resolution_count") or 0)
        or any(
            int(coverage.get(key) or 0) != 0
            for key in (
                "missing_resolution_count",
                "duplicate_resolution_count",
                "stale_batch_count",
                "stale_revision_count",
                "missing_match_key_count",
            )
        )
    ):
        raise RuntimeError("vendor match-key upgrade receipt is not verified")
    return dict(payload)


def _migration_ledger_readback_sql() -> str:
    versions = ",".join(f"'{version}'" for version, _path in MIGRATION_PATHS)
    return (
        "select migration_version || '|' || filename || '|' || sha256 "
        "from public.phase9_shadow_migrations "
        f"where migration_version in ({versions}) "
        "order by migration_version"
    )


def _migration_schema_readback_sql() -> str:
    return (
        "select table_name || '.' || column_name "
        "from information_schema.columns "
        "where table_schema = 'public' and "
        "((table_name = 'source_transactions' and column_name in "
        "('source_form_key','identity_version','transaction_parent_hash',"
        "'canonical_fingerprint','occurrence_ordinal','raw_row_hash',"
        "'canonical_content_hash','retirement_reason')) or "
        "(table_name = 'source_import_batches' and column_name in "
        "('source_form_key','file_sha256','raw_multiset_hash',"
        "'canonical_multiset_hash','business_changed','receipt_status')) or "
        "(table_name = 'business_flow_projection_leaf_rows' and column_name in "
        "('contract_match_code','contract_match_section_code',"
        "'contract_match_division_code')) or "
        "(table_name = 'business_vendor_resolution_rows' and column_name in "
        "('effective_match_key'))) "
        "union all select 'index.' || indexname from pg_indexes "
        "where schemaname = 'public' and indexname in "
        "('uq_source_transactions_ramp_identity_v2',"
        "'idx_source_transactions_ramp_form_retirement',"
        "'idx_source_import_batches_ramp_form_receipts',"
        "'idx_business_flow_leaf_global_contract_row',"
        "'idx_business_flow_leaf_global_contract_code',"
        "'idx_business_flow_leaf_global_contract_section',"
        "'idx_business_flow_leaf_global_contract_division',"
        "'idx_business_flow_leaf_active_source_identity',"
        "'idx_source_transactions_active_identity',"
        "'idx_business_vendor_resolution_coverage_identity',"
        "'idx_business_vendor_resolution_effective_match') "
        "union all select 'generated_definitions|' || "
        "jsonb_object_agg(attribute.attname,"
        "pg_get_expr(definition.adbin,definition.adrelid,true) "
        "order by attribute.attname)::text "
        "from pg_attribute attribute "
        "join pg_attrdef definition "
        "on definition.adrelid=attribute.attrelid "
        "and definition.adnum=attribute.attnum "
        "where attribute.attrelid="
        "'public.business_flow_projection_leaf_rows'::regclass "
        "and attribute.attname in "
        "('contract_match_code','contract_match_section_code',"
        "'contract_match_division_code') "
        "union all select 'index_definitions|' || "
        "jsonb_object_agg(index_class.relname,"
        "pg_get_indexdef(index_row.indexrelid,0,true) "
        "order by index_class.relname)::text "
        "from pg_index index_row "
        "join pg_class index_class on index_class.oid=index_row.indexrelid "
        "where index_row.indrelid in "
        "('public.business_flow_projection_leaf_rows'::regclass,"
        "'public.source_transactions'::regclass,"
        "'public.business_vendor_resolution_rows'::regclass) "
        "and index_class.relname in "
        "('idx_business_flow_leaf_global_contract_row',"
        "'idx_business_flow_leaf_global_contract_code',"
        "'idx_business_flow_leaf_global_contract_section',"
        "'idx_business_flow_leaf_global_contract_division',"
        "'idx_business_flow_leaf_active_source_identity',"
        "'idx_source_transactions_active_identity',"
        "'idx_business_vendor_resolution_coverage_identity',"
        "'idx_business_vendor_resolution_effective_match') order by 1"
    )


def _deploy_restart_readback(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    release_source_binding: dict[str, Any],
    expected_business_image_id: str,
) -> tuple[list[StepResult], dict[str, Any]]:
    server_dir = str(plan["server_dir"]).rstrip("/")
    compose_file = Path(str(plan["compose_path"])).name
    command_receipts: list[dict[str, Any]] = []

    def run_remote(
        stage: str,
        command: str,
        *,
        timeout: int,
    ) -> str:
        completed = _ssh(values, command, timeout=timeout)
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        command_receipts.append(
            {
                "stage": stage,
                "command_sha256": _text_sha256(command),
                "exit_code": completed.returncode,
                "stdout_bytes": len(stdout.encode("utf-8")),
                "stdout_sha256": _text_sha256(stdout),
                "stderr_bytes": len(stderr.encode("utf-8")),
                "stderr_sha256": _text_sha256(stderr),
            }
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"remote deployment stage {stage} failed with rc={completed.returncode}; "
                f"stdout_sha256={_text_sha256(stdout)}; "
                f"stderr_sha256={_text_sha256(stderr)}"
            )
        return stdout

    compose_command = f"compose -f {shlex.quote(compose_file)}"
    remote_prefix = f"cd {shlex.quote(server_dir)} && "
    services_stdout = run_remote(
        "verify:compose",
        f"{remote_prefix}{_docker_cmd(f'{compose_command} config --services')}",
        timeout=120,
    )
    configured_services = {line.strip() for line in services_stdout.splitlines() if line.strip()}
    required_services = set(_MANAGED_PRODUCTION_SERVICES)
    if not required_services.issubset(configured_services):
        raise RuntimeError("compose config does not contain all managed services")
    trusted_proxy_terminal = run_remote(
        "verify:trusted-proxy-topology",
        remote_prefix + _trusted_proxy_topology_command(compose_command),
        timeout=120,
    ).strip()
    if trusted_proxy_terminal != "trusted-proxy-ready":
        raise RuntimeError("trusted proxy topology preflight did not reach ready")

    migration_contracts = _migration_contracts()
    run_remote(
        "migration:apply-042-044",
        _migration_apply_command(migration_contracts),
        timeout=600,
    )
    ledger_stdout = run_remote(
        "migration:ledger-readback",
        (
            "docker exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
            "-U postgres -d postgres -c " + shlex.quote(_migration_ledger_readback_sql())
        ),
        timeout=60,
    )
    schema_stdout = run_remote(
        "migration:schema-readback",
        (
            "docker exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
            "-U postgres -d postgres -c " + shlex.quote(_migration_schema_readback_sql())
        ),
        timeout=60,
    )
    migration_readback = _parse_migration_readback(
        ledger_stdout=ledger_stdout,
        schema_stdout=schema_stdout,
        contracts=migration_contracts,
    )

    run_remote(
        "deploy:quiesce-business-api",
        f"{remote_prefix}{_docker_cmd(f'{compose_command} stop business_api')}",
        timeout=300,
    )
    upgrade_compose_command = (
        f"{compose_command} run --rm --no-deps --no-build --pull never business_api "
        "python -m business_api.vendor_match_key_upgrade"
    )
    upgrade_command = f"{remote_prefix}{_docker_cmd(upgrade_compose_command)}"
    pre_restart_upgrade = _parse_vendor_match_key_upgrade(
        run_remote(
            "upgrade:vendor-match-keys",
            upgrade_command,
            timeout=600,
        )
    )
    run_remote(
        "deploy:restart",
        (
            f"{remote_prefix}"
            f"{_docker_cmd(f'{compose_command} up -d --no-deps --no-build --pull never business_api projection_job_executor diagnostics_retention')}"
            f" && {_docker_cmd(f'{compose_command} restart kong')}"
        ),
        timeout=600,
    )
    trusted_proxy_post_terminal = run_remote(
        "readback:trusted-proxy-topology",
        remote_prefix + _trusted_proxy_topology_command(compose_command),
        timeout=120,
    ).strip()
    if trusted_proxy_post_terminal != "trusted-proxy-ready":
        raise RuntimeError("trusted proxy topology postcheck did not reach ready")
    post_restart_upgrade = _parse_vendor_match_key_upgrade(
        run_remote(
            "readback:vendor-match-keys",
            upgrade_command,
            timeout=600,
        )
    )
    docker_inspect = _docker_cmd("inspect --format '{{json .}}' $ids")
    inspect_command = (
        f"cd {shlex.quote(server_dir)} && "
        f"ids=$( {_docker_cmd(f'{compose_command} ps -q business_api projection_job_executor diagnostics_retention')} ); "
        'test -n "$ids" && '
        f"{docker_inspect}"
    )
    inspect_stdout = run_remote(
        "readback:containers",
        inspect_command,
        timeout=120,
    )
    services = _parse_deployed_services(
        inspect_stdout, expected_image_id=expected_business_image_id
    )
    return (
        [
            _step(
                "verify:compose",
                "pass",
                "compose contains business_api and diagnostics_retention",
            ),
            _step(
                "verify:trusted-proxy-topology",
                "pass",
                "business_api trusts only the verified Kong proxy address",
            ),
            _step(
                "migration:apply-042-044",
                "pass",
                "migrations 042 through 044 applied in one hash-bound transaction",
            ),
            _step(
                "migration:readback",
                "pass",
                "ordered migration ledger and schema identity match 042 through 044",
            ),
            _step(
                "deploy:quiesce-business-api",
                "pass",
                "legacy writer stopped before match-key upgrade",
            ),
            _step(
                "upgrade:vendor-match-keys",
                "pass",
                "legacy rows upgraded with Python casefold before service replacement",
            ),
            _step(
                "deploy:restart",
                "pass",
                "business services replaced and Kong restarted",
            ),
            _step(
                "readback:trusted-proxy-topology",
                "pass",
                "ingress, Kong and business_api preserve client-IP authority",
            ),
            _step(
                "readback:vendor-match-keys",
                "pass",
                "post-restart full match-key verification is exact",
            ),
            _step(
                "evidence:local-release-source",
                "pass",
                "exact H/tree/source archive remains in local deployment evidence",
            ),
            _step(
                "readback:containers",
                "pass",
                "all managed services use the approved image and 10m x 3 logs",
            ),
        ],
        {
            "release_source": dict(release_source_binding),
            "release_source_scope": "local_only",
            "services": services,
            "trusted_proxy_verified": True,
            "migration": migration_readback,
            "vendor_match_key_upgrade": {
                "before_restart": pre_restart_upgrade,
                "after_restart": post_restart_upgrade,
            },
            "command_receipts": command_receipts,
        },
    )


def apply_plan(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    cutover_run_id: str,
    operator_identity: str,
    public_8443_reopen_evidence: Path,
    production_backup_evidence: Path,
    production_deploy_gate: Path,
    expected_production_deploy_gate_sha256: str,
    expected_backup_target_sha256: str,
    expected_current_image_ids: set[str],
    expected_rollback_image_ids: set[str],
    expected_business_image_id: str,
    expected_business_rollback_image_id: str,
    rollback_evidence_out: Path,
    release_source_binding: dict[str, Any],
    generated_at: datetime | None = None,
) -> tuple[list[StepResult], dict[str, Any], dict[str, Any]]:
    results: list[StepResult] = []
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    kong_path = str(plan["kong_path"])
    run_id, operator, _, rollback_path, reopen = _validate_apply_rollback_inputs(
        cutover_run_id=cutover_run_id,
        operator_identity=operator_identity,
        public_8443_reopen_evidence=public_8443_reopen_evidence,
        rollback_evidence_out=rollback_evidence_out,
    )
    production_backup = _load_production_prewrite_backup(
        production_backup_evidence,
        expected_binding=release_source_binding,
    )
    created_at = generated_at or datetime.now(UTC)
    if created_at.tzinfo is None:
        raise ValueError("generated_at must include a timezone")
    created_at = created_at.astimezone(UTC)
    business_image_id = _clean_image_id(expected_business_image_id, field="expected business image")
    rollback_image_id = _clean_image_id(
        expected_business_rollback_image_id,
        field="expected business rollback image",
    )
    storage_gate = load_production_deploy_gate(
        production_deploy_gate,
        expected_sha256=expected_production_deploy_gate_sha256,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        required_service_images=dict.fromkeys(_MANAGED_PRODUCTION_SERVICES, business_image_id),
        required_rollback_service_images=dict.fromkeys(
            _MANAGED_PRODUCTION_SERVICES, rollback_image_id
        ),
        expected_backup_target_sha256=expected_backup_target_sha256,
        now=created_at,
    )
    results.append(
        _step(
            "verify:production-deploy-gate",
            "pass",
            "disk, backup freshness and exact current/rollback images are ready",
        )
    )
    business_image = _verify_prebuilt_business_image(
        values,
        image_reference=_immutable_business_image_reference(values),
        expected_image_id=business_image_id,
    )
    results.append(
        _step(
            "verify:prebuilt-business-image",
            "pass",
            "immutable image reference resolves to the approved current image",
        )
    )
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
        rollback_business_image_id=rollback_image_id,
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

    results.append(
        _step(
            "retain:local-release-source",
            "pass",
            "exact source binding retained in evidence; no source sent to production",
        )
    )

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
        results.append(
            _step("patch:env", "skip", "remote env already contains business_api settings")
        )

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
        results.append(
            _step("patch:compose", "skip", "compose already contains business_api service")
        )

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

    deploy_steps, deployment_readback = _deploy_restart_readback(
        values,
        plan,
        release_source_binding=release_source_binding,
        expected_business_image_id=business_image_id,
    )
    deployment_readback["business_image"] = business_image
    deployment_readback["production_deploy_gate"] = storage_gate
    deployment_readback["production_prewrite_backup"] = production_backup
    results.extend(deploy_steps)
    return results, rollback, deployment_readback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--target", choices=("staging", "prod"), default="prod")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--cutover-run-id", default="")
    parser.add_argument("--operator-identity", default="")
    parser.add_argument("--public-8443-reopen-evidence", type=Path, default=None)
    parser.add_argument("--production-backup-evidence", type=Path, default=None)
    parser.add_argument("--production-deploy-gate", type=Path, default=None)
    parser.add_argument("--expected-production-deploy-gate-sha256", default="")
    parser.add_argument("--expected-backup-target-sha256", default="")
    parser.add_argument("--expected-current-image-id", action="append", default=[])
    parser.add_argument("--expected-rollback-image-id", action="append", default=[])
    parser.add_argument("--expected-business-image-id", default="")
    parser.add_argument("--expected-business-rollback-image-id", default="")
    parser.add_argument("--rollback-evidence-out", type=Path, default=None)
    parser.add_argument("--expected-commit", default="")
    parser.add_argument("--expected-tree", default="")
    parser.add_argument("--source-archive", type=Path, default=None)
    parser.add_argument("--expected-source-archive-sha256", default="")
    parser.add_argument("--business-scenario", type=Path, default=None)
    parser.add_argument("--promote-min-client-floor", action="store_true")
    parser.add_argument("--prepared-manifest", type=Path, default=None)
    parser.add_argument("--feed-promotion-readback", type=Path, default=None)
    parser.add_argument(
        "--business-api-base-url",
        default="https://api.costflowx.com/business-api",
    )
    parser.add_argument("--i-understand-min-client-floor", action="store_true")
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    if args.promote_min_client_floor:
        if args.target != "prod":
            raise SystemExit("MIN_CLIENT_VERSION promotion only supports --target prod")
        if args.json_out is None:
            raise SystemExit("--json-out is required for MIN_CLIENT_VERSION promotion")
        output_path = args.json_out.expanduser().resolve()
        if output_path.exists():
            raise ValueError(
                f"refusing to overwrite immutable MIN_CLIENT_VERSION evidence: {output_path}"
            )
        if args.prepared_manifest is None or args.feed_promotion_readback is None:
            raise SystemExit(
                "MIN_CLIENT_VERSION promotion requires --prepared-manifest "
                "and --feed-promotion-readback"
            )
        prepared, feed_receipt = _load_feed_promotion_binding(
            prepared_manifest_path=args.prepared_manifest,
            feed_promotion_readback_path=args.feed_promotion_readback,
        )
        if not args.apply:
            report = {
                "schema": "costflow.min_client_floor_plan.v1",
                "release_version": "2.2.2",
                "mode": "dry-run",
                "target": "prod",
                "production_untouched": True,
                "ready_to_apply": True,
                "binding": dict(prepared["binding"]),
                "feed_readback": dict(feed_receipt["feed_readback"]),
                "requested": {
                    "before": "2.2.1",
                    "after": "2.2.2",
                    "restart_service": "business_api",
                },
            }
            _write_immutable_json(output_path, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        if not args.i_understand_min_client_floor:
            raise SystemExit(
                "MIN_CLIENT_VERSION production promotion requires --i-understand-min-client-floor"
            )
        promotion_current_ids = clean_image_ids(
            args.expected_current_image_id, field="expected current"
        )
        promotion_rollback_ids = clean_image_ids(
            args.expected_rollback_image_id, field="expected rollback"
        )
        promotion_business_image = _clean_image_id(
            _required_apply_value(
                args.expected_business_image_id,
                option="--expected-business-image-id",
            ),
            field="expected business image",
        )
        promotion_rollback_image = _clean_image_id(
            _required_apply_value(
                args.expected_business_rollback_image_id,
                option="--expected-business-rollback-image-id",
            ),
            field="expected business rollback image",
        )
        promotion_gate = load_production_deploy_gate(
            args.production_deploy_gate,
            expected_sha256=_required_apply_value(
                args.expected_production_deploy_gate_sha256,
                option="--expected-production-deploy-gate-sha256",
            ),
            expected_current_image_ids=promotion_current_ids,
            expected_rollback_image_ids=promotion_rollback_ids,
            required_service_images=dict.fromkeys(
                _MANAGED_PRODUCTION_SERVICES, promotion_business_image
            ),
            required_rollback_service_images=dict.fromkeys(
                _MANAGED_PRODUCTION_SERVICES, promotion_rollback_image
            ),
            expected_backup_target_sha256=_required_apply_value(
                args.expected_backup_target_sha256,
                option="--expected-backup-target-sha256",
            ),
        )
        # Resolve the exact SSH identity before the first remote operation.
        _ssh_base(values)
        report = promote_min_client_floor(
            values,
            prepared_manifest_path=args.prepared_manifest,
            feed_promotion_readback_path=args.feed_promotion_readback,
            operator_identity=args.operator_identity,
            business_api_base_url=args.business_api_base_url,
            production_deploy_gate=promotion_gate,
            expected_business_image_id=promotion_business_image,
        )
        _write_immutable_json(output_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    rollback_binding: tuple[str, str, Path, Path, dict[str, Any]] | None = None
    release_source_binding: dict[str, Any] | None = None
    expected_current_image_ids: set[str] = set()
    expected_rollback_image_ids: set[str] = set()
    expected_business_image_id = ""
    expected_business_rollback_image_id = ""
    if args.apply:
        if args.target != "prod":
            raise SystemExit("--apply only supports --target prod")
        if args.json_out is None:
            raise SystemExit("--json-out is required with --apply")
        report_path = args.json_out.expanduser().resolve()
        if report_path.exists():
            raise ValueError(f"refusing to overwrite immutable deployment evidence: {report_path}")
        cutover_run_id = args.cutover_run_id or values.get("PHASE9_CUTOVER_RUN_ID", "")
        operator_identity = args.operator_identity or values.get("PHASE9_OPERATOR_IDENTITY", "")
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
            raise ValueError("--json-out and --rollback-evidence-out must be different files")
        expected_current_image_ids = clean_image_ids(
            args.expected_current_image_id,
            field="expected current",
        )
        expected_rollback_image_ids = clean_image_ids(
            args.expected_rollback_image_id,
            field="expected rollback",
        )
        expected_business_image_id = _clean_image_id(
            _required_apply_value(
                args.expected_business_image_id,
                option="--expected-business-image-id",
            ),
            field="expected business image",
        )
        expected_business_rollback_image_id = _clean_image_id(
            _required_apply_value(
                args.expected_business_rollback_image_id,
                option="--expected-business-rollback-image-id",
            ),
            field="expected business rollback image",
        )
        release_source_binding = _validate_release_source_binding(
            expected_commit=_required_apply_value(
                args.expected_commit,
                option="--expected-commit",
            ),
            expected_tree=_required_apply_value(
                args.expected_tree,
                option="--expected-tree",
            ),
            source_archive=args.source_archive,
            expected_source_archive_sha256=_required_apply_value(
                args.expected_source_archive_sha256,
                option="--expected-source-archive-sha256",
            ),
            business_scenario=args.business_scenario,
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
    else:
        plan = build_offline_plan(values, target=args.target)
        steps = [
            _step(
                "plan:offline",
                "pass",
                "deployment plan built without SSH, subprocess, or network access",
            )
        ]

    rollback_report: dict[str, Any] | None = None
    deployment_readback: dict[str, Any] | None = None
    if args.apply:
        assert rollback_binding is not None
        assert release_source_binding is not None
        run_id, operator, reopen_path, rollback_path, _ = rollback_binding
        applied_steps, rollback_payload, deployment_readback = apply_plan(
            values,
            plan,
            cutover_run_id=run_id,
            operator_identity=operator,
            public_8443_reopen_evidence=reopen_path,
            production_backup_evidence=args.production_backup_evidence,
            production_deploy_gate=args.production_deploy_gate,
            expected_production_deploy_gate_sha256=_required_apply_value(
                args.expected_production_deploy_gate_sha256,
                option="--expected-production-deploy-gate-sha256",
            ),
            expected_backup_target_sha256=_required_apply_value(
                args.expected_backup_target_sha256,
                option="--expected-backup-target-sha256",
            ),
            expected_current_image_ids=expected_current_image_ids,
            expected_rollback_image_ids=expected_rollback_image_ids,
            expected_business_image_id=expected_business_image_id,
            expected_business_rollback_image_id=expected_business_rollback_image_id,
            rollback_evidence_out=rollback_path,
            release_source_binding=release_source_binding,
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

    generated_at = datetime.now(UTC).isoformat()
    public_plan = {
        key: value
        for key, value in plan.items()
        if key not in {"env_new", "compose_new", "kong_new"}
    }
    if args.apply:
        assert release_source_binding is not None
        assert deployment_readback is not None
        assert rollback_report is not None
        report = {
            "schema": RELEASE_EVIDENCE_SCHEMA,
            "evidence_type": DEPLOYED_SOURCE_EVIDENCE_TYPE,
            "release_version": "2.2.2",
            "production_version": "2.2.2",
            "generated_at": generated_at,
            "terminal_status": "passed",
            "ready": True,
            "mode": "apply",
            "target": args.target,
            "binding": release_source_binding,
            "steps": [asdict(step) for step in steps],
            "plan": public_plan,
            "deployment_readback": deployment_readback,
            "rollback_evidence": rollback_report,
            "production_prewrite_backup": deployment_readback["production_prewrite_backup"],
            "artifacts": [
                {
                    "label": "production_prewrite_backup",
                    "path": deployment_readback["production_prewrite_backup"]["path"],
                    "size": deployment_readback["production_prewrite_backup"]["size"],
                    "sha256": deployment_readback["production_prewrite_backup"]["sha256"],
                },
                {
                    "label": "deployment_rollback",
                    "path": rollback_report["path"],
                    "size": Path(rollback_report["path"]).stat().st_size,
                    "sha256": rollback_report["sha256"],
                },
            ],
        }
    else:
        report = {
            "schema": DEPLOY_PLAN_SCHEMA,
            "generated_at": generated_at,
            "mode": "dry-run",
            "target": args.target,
            "production_untouched": True,
            "steps": [asdict(step) for step in steps],
            "plan": public_plan,
            "rollback_evidence": None,
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        _write_immutable_json(args.json_out.expanduser().resolve(), report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

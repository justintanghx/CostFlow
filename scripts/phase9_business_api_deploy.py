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
import ipaddress
import json
import re
import shlex
import subprocess
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

import release_226_tail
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
PRODUCT_RECOVERY_DEPLOY_SCHEMA = "costflow.product_recovery_deploy.v1"
PRODUCT_RECOVERY_FLOOR_SCHEMA = "costflow.product_recovery_floor.v1"
FEED_PROMOTION_READBACK_SCHEMA = "costflow.feed_promotion_readback.v1"
PRODUCTION_PREWRITE_BACKUP_SCHEMA = "costflow.production_prewrite_backup.v1"
PROVIDER_FIREWALL_SNAPSHOT_SCHEMA = "costflow.provider_firewall_snapshot.v1"
MIGRATION_PATHS = (
    ("042", ROOT / "business_api" / "sql" / "042_ramp_identity_v2.sql"),
    ("043", ROOT / "business_api" / "sql" / "043_phase7_read_plan_indexes.sql"),
    (
        "044",
        ROOT / "business_api" / "sql" / "044_source_projection_coverage_backfill.sql",
    ),
)
CANDIDATE_059_PROFILE = "financial-input-seals-059"
CANDIDATE_059_PREVIOUS_VERSIONS = ("2.3.3", "2.3.4")
CANDIDATE_059_SHA256 = "6fa0bc07b7cf8d55c1f395d5464423c7f28925e7d64eb2aefaa99f8fb51c719e"
CANDIDATE_059_FILENAME = "059_project_financial_input_seals.sql"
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
    completed = _run(["git", "-C", str(ROOT), *args])
    if completed.returncode != 0:
        raise RuntimeError(
            (completed.stderr or completed.stdout or "").strip() or f"git {' '.join(args)} failed"
        )
    return (completed.stdout or "").strip()


def _load_product_recovery_signed_build(
    path: Path,
    *,
    git_output: Callable[[list[str]], str] = _git_output,
) -> dict[str, Any]:
    """Validate the 2.4.0 signed manifest and the current exact-H checkout."""

    signed, binding, _assets, asset_set_sha256 = release_226_tail._validate_signed_build(
        path
    )
    actual_commit = _clean_git_oid(
        git_output(["rev-parse", "HEAD"]),
        field="checkout HEAD",
    )
    actual_tree = _clean_git_oid(
        git_output(["rev-parse", "HEAD^{tree}"]),
        field="checkout tree",
    )
    if actual_commit != binding["commit"] or actual_tree != binding["tree"]:
        raise ValueError("checkout commit/tree does not match the signed build")
    if git_output(["status", "--porcelain"]):
        raise ValueError("release deployment requires a clean exact-H checkout")
    return {
        "signed_build": signed,
        "binding": binding,
        "asset_set_sha256": asset_set_sha256,
    }


def _load_product_recovery_floor_chain(
    *,
    signed_build_manifest_path: Path,
    prepared_manifest_path: Path,
    feed_promotion_readback_path: Path,
    post_promotion_canary_path: Path,
) -> dict[str, Any]:
    """Validate the complete 2.4.0 feed and canary chain before a floor write."""

    signed = _load_product_recovery_signed_build(signed_build_manifest_path)
    prepared = release_226_tail.load_prepared_manifest(prepared_manifest_path)
    if (
        prepared.get("signed_build") != signed["signed_build"]
        or prepared.get("binding") != signed["binding"]
        or prepared.get("asset_set_sha256") != signed["asset_set_sha256"]
    ):
        raise ValueError("prepared promotion does not match the signed build")
    feed_descriptor = release_226_tail._validate_feed_readback(
        feed_promotion_readback_path,
        prepared_path=prepared_manifest_path.resolve(),
        prepared=prepared,
    )
    validated_canary = release_226_tail._validate_canary(
        post_promotion_canary_path,
        prepared=prepared,
    )
    canary_descriptor = release_226_tail._file_descriptor(post_promotion_canary_path)
    if any(
        validated_canary.get(field) != value
        for field, value in canary_descriptor.items()
    ):
        raise ValueError("post-promotion canary changed during validation")
    try:
        feed_receipt = json.loads(
            feed_promotion_readback_path.resolve().read_text(encoding="utf-8-sig")
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("feed promotion readback is unreadable") from exc
    if not isinstance(feed_receipt, dict):
        raise ValueError("feed promotion readback must be an object")
    if _sha256_file(feed_promotion_readback_path.resolve()) != feed_descriptor["sha256"]:
        raise ValueError("feed promotion readback changed during validation")
    return {
        **signed,
        "prepared": prepared,
        "feed_receipt": feed_receipt,
        "feed_descriptor": feed_descriptor,
        "canary_descriptor": canary_descriptor,
    }


def _product_recovery_deploy_report(
    *,
    generated_at: str,
    binding: Mapping[str, Any],
    asset_set_sha256: str,
    signed_build: Mapping[str, Any],
    target: str,
    steps: list[StepResult],
    plan: Mapping[str, Any],
    deployment_readback: Mapping[str, Any],
    rollback_report: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the detailed outer deploy receipt consumed by the 2.4.0 tail."""

    return {
        "schema": PRODUCT_RECOVERY_DEPLOY_SCHEMA,
        "release_version": release_226_tail.RELEASE_VERSION,
        "generated_at": generated_at,
        "terminal_status": "passed",
        "ready": True,
        "mode": "apply",
        "target": target,
        "binding": dict(binding),
        "asset_set_sha256": _clean_sha256(
            asset_set_sha256,
            field="product recovery deploy asset set",
        ),
        "signed_build": dict(signed_build),
        "steps": [asdict(step) for step in steps],
        "plan": dict(plan),
        "deployment_readback": dict(deployment_readback),
        "rollback_evidence": dict(rollback_report),
        "production_prewrite_backup": deployment_readback[
            "production_prewrite_backup"
        ],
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
                "size": Path(str(rollback_report["path"])).stat().st_size,
                "sha256": rollback_report["sha256"],
            },
        ],
    }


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
    cmd: list[str], *, text: bool = True, timeout: int = 60,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        timeout=timeout,
        input=input_bytes,
    )


def _ssh(
    values: dict[str, str], remote_cmd: str, *, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    if len(remote_cmd) > 16000:
        # Windows process creation limits argv size. Stream the exact long
        # command as UTF-8 bytes so Windows also cannot rewrite LF into CRLF.
        result = _run(
            [*_ssh_base(values), "bash", "-s"], text=False, timeout=timeout,
            input_bytes=(remote_cmd + "\n").encode("utf-8"),
        )
        return subprocess.CompletedProcess(
            result.args, result.returncode,
            result.stdout.decode("utf-8", errors="replace"),
            result.stderr.decode("utf-8", errors="replace"),
        )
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
        # Historical release directories can be root-only. Keep the new backup
        # private and owned by the SSH operator; elevate only the source read.
        completed = _ssh(
            values,
            f"umask 077; sudo -n cat -- {shlex.quote(source)} > {shlex.quote(dest)}",
        )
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


def _validated_feed_promotion_binding(
    prepared: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    expected_release_version: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    release_version = str(expected_release_version or "").strip()
    prepared_payload = dict(prepared)
    receipt_payload = dict(receipt)
    binding = prepared_payload.get("binding")
    if (
        not release_version
        or not isinstance(binding, dict)
        or binding.get("release_version") != release_version
        or receipt_payload.get("schema") != FEED_PROMOTION_READBACK_SCHEMA
        or receipt_payload.get("release_version") != release_version
        or receipt_payload.get("ready") is not True
        or receipt_payload.get("feed_published_last") is not True
        or receipt_payload.get("binding") != binding
    ):
        raise ValueError("feed promotion readback is not exact-H ready")
    feed = receipt_payload.get("feed_readback")
    feed = feed if isinstance(feed, dict) else {}
    prepared_feed = next(
        (
            row
            for row in prepared_payload.get("assets", [])
            if isinstance(row, dict) and row.get("role") == "feed"
        ),
        None,
    )
    if (
        prepared_feed is None
        or feed.get("release_version") != release_version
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
    return prepared_payload, receipt_payload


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
    if not isinstance(receipt, dict):
        raise ValueError("feed promotion readback is not exact-H ready")
    return _validated_feed_promotion_binding(
        prepared,
        receipt,
        expected_release_version="2.2.2",
    )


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
    target_version: str = "2.2.2",
    expected_current_version: str = "2.2.1",
    signed_build_manifest_path: Path | None = None,
    post_promotion_canary_path: Path | None = None,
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
    target_floor = str(target_version or "").strip()
    expected_floor = str(expected_current_version or "").strip()
    if not target_floor or not expected_floor or target_floor == expected_floor:
        raise ValueError("MIN_CLIENT_VERSION promotion requires distinct current and target versions")
    successor_chain: dict[str, Any] | None = None
    if target_floor == release_226_tail.RELEASE_VERSION:
        if signed_build_manifest_path is None or post_promotion_canary_path is None:
            raise ValueError(
                "2.4.0 floor promotion requires signed build and post-promotion canary"
            )
        successor_chain = _load_product_recovery_floor_chain(
            signed_build_manifest_path=signed_build_manifest_path,
            prepared_manifest_path=prepared_manifest_path,
            feed_promotion_readback_path=feed_promotion_readback_path,
            post_promotion_canary_path=post_promotion_canary_path,
        )
        prepared = successor_chain["prepared"]
        feed_receipt = successor_chain["feed_receipt"]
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
    if successor_chain is None:
        prepared, feed_receipt = _load_feed_promotion_binding(
            prepared_manifest_path=prepared_manifest_path,
            feed_promotion_readback_path=feed_promotion_readback_path,
        )
        loaded_binding = prepared.get("binding")
        loaded_feed = feed_receipt.get("feed_readback")
        if (
            not isinstance(loaded_binding, dict)
            or loaded_binding.get("release_version") != target_floor
            or not isinstance(loaded_feed, dict)
            or loaded_feed.get("release_version") != target_floor
        ):
            raise ValueError("feed promotion readback is not exact-H ready")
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
    promoted_env = _upsert_env_lines(
        original_env,
        {
            "MIN_CLIENT_VERSION": target_floor,
            "BUSINESS_API_TRUSTED_PROXY_IPS": PRODUCTION_TRUSTED_PROXY_IP,
        },
    )
    feed_sha = _sha256_file(feed_promotion_readback_path.resolve())
    backup_path = f"{env_path}.min-client-{expected_floor}-{feed_sha[:12]}.bak"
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

    compose_plan: dict[str, Any] = {
        "server_dir": server_dir, "compose_path": f"{server_dir}/{compose_file}",
    }
    if target_floor == release_226_tail.RELEASE_VERSION:
        services = _verify_running_business_services(
            values, compose_plan, expected_image_id=approved_image, run_ssh=run_ssh
        )
        compose_plan["compose_chain"] = _capture_compose_chain(
            values, compose_plan, services, run_ssh=run_ssh
        )
    compose = _compose_command(compose_plan)
    prefix = f"cd {shlex.quote(server_dir)} && "
    if (
        remote(
            "min-client:trusted-proxy-preflight",
            prefix + _trusted_proxy_topology_command(compose),
        )
        != "trusted-proxy-ready"
    ):
        raise RuntimeError("trusted proxy topology preflight did not reach ready")
    container_before = remote(
        "min-client:container-preflight",
        (
            f"{prefix}"
            f"{_docker_cmd(f'{compose} exec -T business_api printenv MIN_CLIENT_VERSION')}"
        ),
    )
    public_before = public_readback(business_api_base_url)
    if {
        "remote_env": before,
        "container": container_before,
        "business_api": public_before,
    } != {
        "remote_env": expected_floor,
        "container": expected_floor,
        "business_api": expected_floor,
    }:
        raise RuntimeError("MIN_CLIENT_VERSION pre-change readback mismatch")
    if target_floor == release_226_tail.RELEASE_VERSION:
        _verify_compose_chain(values, compose_plan["compose_chain"], run_ssh=run_ssh)
    copy_remote(values, env_path, backup_path)
    restart = (
        f"{prefix}"
        f"{_docker_cmd(f'{compose} up -d --no-deps --no-build --pull never --force-recreate business_api')}"
    )
    changed = False
    try:
        changed = True
        upload_remote(values, promoted_env, env_path)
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
            "remote_env": target_floor,
            "container": target_floor,
            "business_api": target_floor,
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
                rollback_env = _single_env_value(
                    read_remote(values, env_path), "MIN_CLIENT_VERSION"
                )
                if rollback_env != expected_floor:
                    rollback_errors.append("remote_env_floor_restore_failed")
            except Exception:  # noqa: BLE001
                rollback_errors.append("remote_env_floor_restore_failed")
            try:
                rollback_container = remote(
                    "min-client:rollback-container-readback",
                    (
                        f"{prefix}"
                        f"{_docker_cmd(f'{compose} exec -T business_api printenv MIN_CLIENT_VERSION')}"
                    ),
                )
                if rollback_container != expected_floor:
                    rollback_errors.append("container_floor_restore_failed")
            except Exception:  # noqa: BLE001
                rollback_errors.append("container_floor_restore_failed")
            try:
                if public_readback(business_api_base_url) != expected_floor:
                    rollback_errors.append("business_api_floor_restore_failed")
            except Exception:  # noqa: BLE001
                rollback_errors.append("business_api_floor_restore_failed")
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
    report = {
        "schema": MIN_CLIENT_FLOOR_SCHEMA,
        "release_version": target_floor,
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
            "before": expected_floor,
            "requested": target_floor,
            "remote_env_readback": target_floor,
            "business_api_readback": target_floor,
            "trusted_proxy_verified": True,
            "changed_after_feed_readback": True,
            "service_restart_readback": True,
        },
        "container_env_readback": target_floor,
        "rollback": {
            "remote_backup_path": backup_path,
            "prior_env_sha256": _text_sha256(original_env),
        },
        "command_receipts": command_receipts,
    }
    if successor_chain is None:
        return report
    floor = dict(report["min_client_floor"])
    report.update(
        {
            "schema": PRODUCT_RECOVERY_FLOOR_SCHEMA,
            "terminal_status": "passed",
            "compose_chain": list(compose_plan["compose_chain"]),
            "binding": dict(successor_chain["binding"]),
            "asset_set_sha256": successor_chain["asset_set_sha256"],
            "signed_build": dict(successor_chain["signed_build"]),
            "feed_promotion_readback": dict(successor_chain["feed_descriptor"]),
            "post_promotion_canary": dict(successor_chain["canary_descriptor"]),
            "before": floor["before"],
            "requested": floor["requested"],
            "remote_env_readback": floor["remote_env_readback"],
            "business_api_readback": floor["business_api_readback"],
            "changed_after_feed_readback": True,
            "changed_after_canary": True,
            "service_restart_readback": True,
            "feed_sha256": successor_chain["prepared"]["feed"]["sha256"],
        }
    )
    return report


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


def _publication_environment_block(block: str) -> str:
    for key, default in (("BUSINESS_PROJECT_PUBLICATION_MODE", "eager"), ("BUSINESS_SCALAR_EDIT_MODE", ""),
                         ("BUSINESS_SOURCE_FLOW_DELTAS", "0")):
        expected = f'      {key}: "${{{key}:-{default}}}"'
        matches = list(re.finditer(rf"(?m)^      {key}:\s*.*$", block))
        if len(matches) > 1:
            raise RuntimeError(f"managed compose service has duplicate environment key: {key}")
        if matches:
            match = matches[0]
            block = block[:match.start()] + expected + block[match.end():]
        else:
            marker = "    environment:\n"
            if marker in block:
                block = block.replace(marker, marker + expected + "\n", 1)
            else:
                header_end = block.find("\n") + 1
                block = block[:header_end] + marker + expected + "\n" + block[header_end:]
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
            if service in {"business_api", "projection_job_executor"}:
                block = _publication_environment_block(block)
            patched = _inject_before_marker(patched, block, marker="\n  studio:")
            continue
        start, end = span
        block = _prebuilt_service_block(patched[start:end])
        if service == "business_api":
            block = _business_environment_block(block)
        if service in {"business_api", "projection_job_executor"}:
            block = _publication_environment_block(block)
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
    updates["BUSINESS_PROJECT_PUBLICATION_MODE"] = _requested_publication_mode(values)
    updates["BUSINESS_SCALAR_EDIT_MODE"] = _requested_scalar_edit_mode(values)
    updates["BUSINESS_SOURCE_FLOW_DELTAS"] = _requested_source_flow_deltas(values)
    return updates


def _requested_publication_mode(values: Mapping[str, str]) -> str:
    mode = values.get("BUSINESS_PROJECT_PUBLICATION_MODE", "eager")
    if mode not in {"eager", "deferred_v1"}:
        raise ValueError("BUSINESS_PROJECT_PUBLICATION_MODE must be eager or deferred_v1")
    return mode


def _requested_scalar_edit_mode(values: Mapping[str, str]) -> str:
    mode = values.get("BUSINESS_SCALAR_EDIT_MODE", "")
    if mode not in {"", "atomic_v1"}:
        raise ValueError("BUSINESS_SCALAR_EDIT_MODE must be empty or atomic_v1")
    if mode == "atomic_v1" and _requested_publication_mode(values) != "deferred_v1":
        raise ValueError("atomic_v1 requires BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1")
    return mode


def _requested_source_flow_deltas(values: Mapping[str, str]) -> str:
    value = values.get("BUSINESS_SOURCE_FLOW_DELTAS", "").strip().lower()
    if value in ("1", "true", "yes"):
        return "1"
    if value in ("", "0", "false", "no"):
        return "0"
    raise ValueError("invalid BUSINESS_SOURCE_FLOW_DELTAS")


def _validate_candidate_profile(profile: str | None, release_version: str) -> None:
    if profile is not None and (
        profile != CANDIDATE_059_PROFILE or release_version != release_226_tail.RELEASE_VERSION
    ):
        raise ValueError(
            f"candidate migration profile requires the signed {release_226_tail.RELEASE_VERSION} deployment path"
        )


def _validate_publication_mode_migrations(
    values: Mapping[str, str], release_version: str, *, candidate_migration_profile: str | None = None,
) -> None:
    _validate_candidate_profile(candidate_migration_profile, release_version)
    versions = {item["version"] for item in _migration_contracts(
        release_version, candidate_migration_profile=candidate_migration_profile)}
    if _requested_source_flow_deltas(values) == "1" and "084" not in versions:
        raise RuntimeError("source FLOW deltas require qualified migration 084")
    if _requested_scalar_edit_mode(values) == "atomic_v1" and "086" not in versions:
        raise RuntimeError("atomic_v1 requires qualified migrations through 086")
    if _requested_source_flow_deltas(values) == "1" and "084" not in versions:
        raise RuntimeError("source FLOW deltas require qualified migration 084")
    if release_version == release_226_tail.RELEASE_VERSION and "086" not in versions:
        raise RuntimeError("current release requires migration 086; omit the legacy 059-only profile")
    if _requested_publication_mode(values) == "deferred_v1" and "059" not in versions:
        raise RuntimeError("deferred_v1 requires qualified migration 059; this deployment contract does not apply it")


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
    values: dict[str, str], *, image_reference: str, expected_image_id: str,
    release_source_binding: dict[str, Any] | None = None,
    candidate_migration_profile: str | None = None,
) -> dict[str, Any]:
    if candidate_migration_profile is not None:
        _validate_candidate_profile(candidate_migration_profile, release_226_tail.RELEASE_VERSION)
        if release_source_binding is None:
            raise ValueError("candidate image requires an approved signed source binding")
    image_format = "{{json .}}" if release_source_binding is not None else "{{.Id}}"
    completed = _ssh(
        values,
        _docker_cmd(
            "image inspect --format " + shlex.quote(image_format) + " " + shlex.quote(image_reference)
        ),
        timeout=120,
    )
    if completed.returncode != 0:
        raise RuntimeError("prebuilt business image is missing from production")
    expected = _clean_image_id(expected_image_id, field="expected business image")
    if release_source_binding is not None:
        try:
            inspected = json.loads(completed.stdout)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("prebuilt business image source label readback is invalid") from exc
        if not isinstance(inspected, dict) or inspected.get("Id") != expected:
            raise RuntimeError("prebuilt business image reference resolves to the wrong image")
        expected_labels = {
            "com.costflow.source.commit": _clean_git_oid(
                release_source_binding.get("commit"), field="candidate source commit"
            ),
            "com.costflow.source.tree": _clean_git_oid(
                release_source_binding.get("tree"), field="candidate source tree"
            ),
            "com.costflow.source.archive-sha256": _clean_sha256(
                release_source_binding.get("source_archive_sha256"), field="candidate source archive"
            ),
        }
        config = inspected.get("Config")
        labels = config.get("Labels") if isinstance(config, dict) else None
        if not isinstance(labels, dict) or any(
            labels.get(name) != value for name, value in expected_labels.items()
        ):
            raise RuntimeError("prebuilt business image source labels do not match approved source")
        result = {"reference": image_reference, "image_id": expected, "labels": expected_labels}
        if candidate_migration_profile is not None:
            # Read the fixed member from the exact prebuilt image, without application
            # startup, credentials, network, writable root, or any database access.
            program = (
                "import hashlib,json,signal;from pathlib import Path;signal.alarm(15);"
                f"p=Path('/app/business_api/sql/{CANDIDATE_059_FILENAME}');"
                "assert 0<p.stat().st_size<=1048576;raw=p.read_bytes();"
                "text=raw.decode('utf-8').replace('\\r\\n','\\n');assert '\\r' not in text;"
                "canonical=hashlib.sha256(text.encode('utf-8')).hexdigest();"
                f"assert canonical=='{CANDIDATE_059_SHA256}';"
                "print(json.dumps({'canonical_sha256':canonical,'raw_sha256':hashlib.sha256(raw).hexdigest(),"
                "'bytes':len(raw)}))"
            )
            completed = _ssh(values, _docker_cmd(
                "run --rm --pull never --network none --read-only --cap-drop ALL "
                "--security-opt no-new-privileges --pids-limit 32 --memory 128m --cpus 1 "
                "--user 65534:65534 --env PYTHONDONTWRITEBYTECODE=1 --entrypoint python "
                + shlex.quote(expected) + " -c " + shlex.quote(program)
            ), timeout=30)
            try:
                member = json.loads(completed.stdout)
                valid = (isinstance(member, dict) and member.get("canonical_sha256") == CANDIDATE_059_SHA256
                         and type(member.get("bytes")) is int and 0 < member["bytes"] <= 1048576
                         and re.fullmatch(r"[0-9a-f]{64}", str(member.get("raw_sha256", ""))))
            except (TypeError, ValueError):
                valid = False
            if completed.returncode != 0 or not valid:
                raise RuntimeError("candidate image embedded migration 059 identity mismatch")
            result["candidate_migration"] = {"profile": candidate_migration_profile,
                                             "filename": CANDIDATE_059_FILENAME, **member}
        return result
    rows = [row.strip().lower() for row in completed.stdout.splitlines() if row.strip()]
    if rows != [expected]:
        raise RuntimeError("prebuilt business image reference resolves to the wrong image")
    return {"reference": image_reference, "image_id": expected}


def _verify_running_business_services(
    values: dict[str, str], plan: dict[str, Any], *, expected_image_id: str,
    run_ssh: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    server_dir = str(plan["server_dir"]).rstrip("/")
    service_ids = _docker_cmd(
        "ps -q --filter "
        + shlex.quote(f"label=com.docker.compose.project.working_dir={server_dir}")
        + ' --filter "label=com.docker.compose.service=$service"'
    )
    inspect = _docker_cmd("inspect --format '{{json .}}' $ids")
    command = (
        f"set -eu; cd {shlex.quote(server_dir)}; "
        f"ids=$( for service in {' '.join(_MANAGED_PRODUCTION_SERVICES)}; do {service_ids}; done ); "
        'test -n "$ids"; '
        f"{inspect}"
    )
    completed = (run_ssh or _ssh)(values, command, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError("current production service readback failed before deployment")
    return _parse_deployed_services(
        completed.stdout, expected_image_id=expected_image_id, require_log_rotation=False
    )


def _verify_candidate_previous_release(
    values: dict[str, str], plan: dict[str, Any], *, expected_version: str,
    expected_image_id: str, services: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if expected_version not in CANDIDATE_059_PREVIOUS_VERSIONS:
        raise ValueError("financial-input-seals-059 requires the verified previous version 2.3.3 or 2.3.4")
    completed = _ssh(values, f"cd {shlex.quote(str(plan['server_dir']))} && "
                     + _business_ready_command(_compose_command(plan), expected_version), timeout=300)
    if completed.returncode != 0 or completed.stdout.strip() != "business-ready":
        raise RuntimeError("previous image package/version/readiness verification failed")
    observed = _verify_running_business_services(values, plan, expected_image_id=expected_image_id)
    identities = {name: row["container_id_sha256"] for name, row in services.items()}
    if identities != {name: row["container_id_sha256"] for name, row in observed.items()}:
        raise RuntimeError("previous service identity changed during version verification")
    return {"release_version": expected_version, "image_id": expected_image_id,
            "service_identity_sha256": identities, "package_and_readiness_verified": True}


def _compose_paths(paths: list[str]) -> list[str]:
    if not paths or len(paths) != len(set(paths)):
        raise RuntimeError("compose config chain is empty or duplicated")
    for path in paths:
        parsed = PurePosixPath(path)
        if (
            not parsed.is_absolute() or str(parsed) != path or ".." in parsed.parts
            or "\\" in path or any(ord(char) < 32 for char in path)
            or parsed.suffix not in {".yml", ".yaml", ".json"}
        ):
            raise RuntimeError("compose config chain contains an unsafe absolute path")
    return paths


def _compose_command(plan: Mapping[str, Any]) -> str:
    chain = plan.get("compose_chain")
    if chain is None:
        return f"compose -f {shlex.quote(Path(str(plan['compose_path'])).name)}"
    paths = _compose_paths([str(item["path"]) for item in chain])
    return "compose " + " ".join(f"-f {shlex.quote(path)}" for path in paths)


def _read_compose_descriptor(
    values: dict[str, str], path: str,
    *, run_ssh: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    quoted = shlex.quote(path)
    command = (
        f"test -f {quoted} && test ! -L {quoted} && "
        f"stat -c '%s' -- {quoted} && sha256sum -- {quoted}"
    )
    result = (run_ssh or _ssh)(values, command, timeout=120)
    if result.returncode != 0:
        result = (run_ssh or _ssh)(
            values, "sudo -n sh -c " + shlex.quote(command), timeout=120
        )
    lines = result.stdout.strip().splitlines()
    if result.returncode != 0 or len(lines) != 2 or not lines[0].isdigit() or int(lines[0]) <= 0:
        raise RuntimeError("compose config file readback is incomplete")
    digest = lines[1].split()[0] if lines[1].split() else ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RuntimeError("compose config file hash is invalid")
    return {"path": path, "bytes": int(lines[0]), "sha256": digest}


def _capture_compose_chain(
    values: dict[str, str], plan: Mapping[str, Any], services: Mapping[str, Mapping[str, Any]],
    *, run_ssh: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[dict[str, Any]]:
    observed: list[list[str]] = []
    for service in _MANAGED_PRODUCTION_SERVICES:
        item = services[service]
        if item.get("compose_working_dir") != str(plan["server_dir"]).rstrip("/"):
            raise RuntimeError("compose working directory does not match the production target")
        observed.append(_compose_paths(str(item.get("compose_config_files") or "").split(",")))
    if any(paths != observed[0] for paths in observed[1:]) or observed[0][0] != plan["compose_path"]:
        raise RuntimeError("managed services do not share the exact ordered compose config chain")
    return [_read_compose_descriptor(values, path, run_ssh=run_ssh) for path in observed[0]]


def _verify_compose_chain(
    values: dict[str, str], chain: list[dict[str, Any]],
    *, run_ssh: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> None:
    for item in chain:
        actual = _read_compose_descriptor(values, item["path"], run_ssh=run_ssh)
        if actual != {key: item[key] for key in ("path", "bytes", "sha256")}:
            raise RuntimeError("compose config file changed after preflight")


def _candidate_compose_override(
    image: str, binding: Mapping[str, Any], *, values: Mapping[str, str],
) -> str:
    modes = {
        "BUSINESS_PROJECT_PUBLICATION_MODE": _requested_publication_mode(values),
        "BUSINESS_SCALAR_EDIT_MODE": _requested_scalar_edit_mode(values),
        "BUSINESS_SOURCE_FLOW_DELTAS": _requested_source_flow_deltas(values),
    }
    identity = {
        "COSTFLOW_IMAGE_SOURCE_COMMIT": _clean_git_oid(binding.get("commit"), field="candidate commit"),
        "COSTFLOW_IMAGE_SOURCE_TREE": _clean_git_oid(binding.get("tree"), field="candidate tree"),
        "COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256": _clean_sha256(binding.get("source_archive_sha256"), field="candidate source archive"),
    }
    lines = ["services:"]
    for service in _MANAGED_PRODUCTION_SERVICES:
        lines.extend([
            f"  {service}:", f'    image: "{image}"',
            "    build: !reset null", "    pull_policy: never", "    environment:",
        ])
        lines.extend(f'      {key}: "{value}"' for key, value in identity.items())
        if service in {"business_api", "projection_job_executor"}:
            # Successor releases retain the whole legacy Compose chain instead
            # of patching its base file. Pass both selected modes explicitly,
            # including the empty scalar mode, through this final override.
            lines.extend(f'      {key}: "{value}"' for key, value in modes.items())
        lines.extend([
            "    logging:", "      driver: json-file",
            '      options: {max-size: "10m", max-file: "3"}',
        ])
    return "\n".join(lines) + "\n"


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
    release_version: str = "2.2.2",
    provider_firewall_snapshot: Path | None = None,
    expected_provider_firewall_snapshot_sha256: str = "",
    expected_public_ip: str = "",
    now: datetime | None = None,
) -> tuple[str, str, Path, Path, dict[str, Any]]:
    run_id = _required_apply_value(cutover_run_id, option="--cutover-run-id")
    operator = _required_apply_value(operator_identity, option="--operator-identity")
    if release_version == release_226_tail.RELEASE_VERSION:
        if public_8443_reopen_evidence is not None:
            raise ValueError("2.4.0 provider firewall snapshot cannot use public 8443 reopen evidence")
        if provider_firewall_snapshot is None:
            raise SystemExit("--provider-firewall-snapshot is required for release 2.4.0")
        reopen_path = provider_firewall_snapshot.expanduser().resolve()
    elif provider_firewall_snapshot is not None or expected_provider_firewall_snapshot_sha256:
        raise ValueError("provider firewall snapshot is only supported for release 2.4.0")
    elif public_8443_reopen_evidence is None:
        raise SystemExit("--public-8443-reopen-evidence is required with --apply")
    else:
        reopen_path = public_8443_reopen_evidence.expanduser().resolve()
    if rollback_evidence_out is None:
        raise SystemExit("--rollback-evidence-out is required with --apply")
    rollback_path = rollback_evidence_out.expanduser().resolve()
    if rollback_path.exists():
        raise ValueError(f"refusing to overwrite immutable rollback evidence: {rollback_path}")
    reopen = (
        _load_provider_firewall_snapshot(
            reopen_path,
            expected_sha256=expected_provider_firewall_snapshot_sha256,
            expected_public_ip=expected_public_ip,
            now=now or datetime.now(UTC),
        )
        if release_version == release_226_tail.RELEASE_VERSION
        else _load_public_reopen_evidence(reopen_path)
    )
    return run_id, operator, reopen_path, rollback_path, reopen


def _load_provider_firewall_snapshot(
    path: Path, *, expected_sha256: str, expected_public_ip: str, now: datetime
) -> dict[str, Any]:
    approved_hash = _clean_sha256(expected_sha256, field="provider firewall snapshot")
    resolved = path.resolve()
    try:
        raw = resolved.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("provider firewall snapshot is unreadable") from exc
    digest = hashlib.sha256(raw).hexdigest()
    if digest != approved_hash:
        raise ValueError("provider firewall snapshot SHA-256 does not match approval")
    if (
        not isinstance(payload, dict)
        or payload.get("schema") != PROVIDER_FIREWALL_SNAPSHOT_SCHEMA
        or payload.get("provider") != "tencent-cloud"
        or payload.get("mode") not in {"console_read_only", "provider_read_only"}
        or not str(payload.get("instance_id") or "").strip()
        or not str(payload.get("region") or "").strip()
        or not expected_public_ip
        or payload.get("public_ip") != expected_public_ip
    ):
        raise ValueError("provider firewall snapshot identity or production target is invalid")
    try:
        ipaddress.ip_address(expected_public_ip)
        captured = datetime.fromisoformat(str(payload.get("captured_at") or "").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("provider firewall snapshot target or timestamp is invalid") from exc
    if captured.tzinfo is None or now.tzinfo is None:
        raise ValueError("provider firewall snapshot timestamp must include a timezone")
    if not -timedelta(minutes=1) <= now - captured <= timedelta(minutes=10):
        raise ValueError("provider firewall snapshot is stale or from the future")
    if payload["mode"] == "console_read_only":
        source = urllib.parse.urlparse(str(payload.get("source_url") or ""))
        if (
            source.scheme != "https"
            or source.netloc != "console.cloud.tencent.com"
            or source.path != "/lighthouse/instance/detail"
            or not source.query
            or urllib.parse.parse_qs(source.query).get("id") != [payload["instance_id"]]
        ):
            raise ValueError("provider firewall snapshot console source URL is invalid")
    raw_rules = payload.get("rules")
    if (
        not isinstance(raw_rules, list)
        or not raw_rules
        or type(payload.get("rule_count")) is not int
        or payload["rule_count"] != len(raw_rules)
    ):
        raise ValueError("provider firewall snapshot rule count is incomplete")
    rules: list[dict[str, str]] = []
    for raw_rule in raw_rules:
        if not isinstance(raw_rule, dict) or set(raw_rule) != {
            "protocol", "port", "cidr", "action", "description"
        }:
            raise ValueError("provider firewall snapshot rule fields are incomplete")
        rule = {
            name: str(value) if name == "description" else str(value).strip()
            for name, value in raw_rule.items()
        }
        rule["protocol"] = rule["protocol"].upper()
        rule["action"] = rule["action"].upper()
        rule["port"] = rule["port"].upper()
        if rule["protocol"] not in {"TCP", "UDP", "ICMP", "ICMPV6", "ALL"} or rule["action"] not in {"ACCEPT", "DROP"}:
            raise ValueError("provider firewall snapshot protocol or action is invalid")
        try:
            rule["cidr"] = str(ipaddress.ip_network(rule["cidr"], strict=False))
        except ValueError as exc:
            raise ValueError("provider firewall snapshot rule CIDR is invalid") from exc
        includes_8443 = rule["port"] in {"ALL", "*"}
        if not includes_8443:
            for interval in rule["port"].split(","):
                match = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", interval)
                if match is None:
                    raise ValueError("provider firewall snapshot port expression is invalid")
                first = int(match[1])
                last = int(match[2] or match[1])
                if not 1 <= first <= last <= 65535:
                    raise ValueError("provider firewall snapshot port range is invalid")
                includes_8443 = includes_8443 or first <= 8443 <= last
        if rule["action"] == "ACCEPT" and rule["protocol"] in {"TCP", "ALL"} and includes_8443:
            raise ValueError("provider firewall snapshot still allows public TCP 8443")
        rules.append(rule)
    return {
        **payload,
        "path": str(resolved),
        "bytes": len(raw),
        "sha256": digest,
        "rules": rules,
        "firewall_unchanged": True,
    }


def _load_production_prewrite_backup(
    path: Path | None,
    *,
    expected_binding: Mapping[str, Any],
    expected_release_version: str = "2.2.2",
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
    release_version = str(expected_release_version or "").strip()
    if release_version == "2.2.2":
        binding = _normalized_release_binding(
            payload.get("binding"),
            label="production pre-write backup binding",
            require_archive_file=True,
        )
    elif release_version == release_226_tail.RELEASE_VERSION:
        raw_binding = payload.get("binding")
        if not isinstance(raw_binding, dict) or set(raw_binding) != {
            "commit",
            "tree",
            "source_archive_path",
            "source_archive_sha256",
        }:
            raise ValueError("production pre-write backup successor binding is incomplete")
        archive = Path(str(raw_binding.get("source_archive_path") or "")).resolve()
        binding = {
            "commit": _clean_git_oid(
                raw_binding.get("commit"),
                field="production pre-write backup binding commit",
            ),
            "tree": _clean_git_oid(
                raw_binding.get("tree"),
                field="production pre-write backup binding tree",
            ),
            "source_archive_path": str(archive),
            "source_archive_sha256": _clean_sha256(
                raw_binding.get("source_archive_sha256"),
                field="production pre-write backup binding source archive",
            ),
        }
        if not archive.is_file() or _sha256_file(archive) != binding["source_archive_sha256"]:
            raise ValueError("production pre-write backup successor source archive changed")
    else:
        raise ValueError("production pre-write backup release version is unsupported")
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
        or payload.get("release_version") != release_version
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
    protected_paths.extend(
        f"{root}/compose-{index}.before" for index in range(1, len(plan.get("compose_chain", [])))
    )
    ensure_absent = "; ".join(f"test ! -e {shlex.quote(path)}" for path in protected_paths)
    archive_command = (
        "set -eu; umask 077; "
        f"if ! mkdir -p {shlex.quote(root)}; then "
        f"test ! -e {shlex.quote(root)}; test ! -L {shlex.quote(root)}; "
        "sudo -n install -d -m 700 -o \"$(id -u)\" -g \"$(id -g)\" -- "
        f"{shlex.quote(root)}; fi; {ensure_absent}; "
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
    compose_chain: list[dict[str, Any]] = []
    for index, item in enumerate(plan.get("compose_chain", [])):
        backup = compose_backup if index == 0 else f"{root}/compose-{index}.before"
        if index:
            _copy_remote_file(values, item["path"], backup)
        copied = _read_compose_descriptor(values, backup)
        if copied["sha256"] != item["sha256"] or copied["bytes"] != item["bytes"]:
            raise RuntimeError("preserved compose config does not match its preflight hash")
        compose_chain.append({**item, "backup_path": backup})
    return {
        "root": root,
        "source_archive": source_archive,
        "source_sha256": source_sha256,
        "env_backup": env_backup,
        "compose_backup": compose_backup,
        "kong_backup": kong_backup,
        "timestamp": timestamp,
        **({"compose_chain": compose_chain} if compose_chain else {}),
    }


def _rollback_payload(
    *,
    plan: dict[str, Any],
    cutover_run_id: str,
    operator_identity: str,
    reopen: dict[str, Any],
    preserved: dict[str, Any],
    rollback_business_image_id: str,
    release_version: str = "2.2.2",
    candidate_migration_profile: str | None = None,
    generated_at: datetime,
) -> dict[str, Any]:
    if release_version not in {"2.2.2", release_226_tail.RELEASE_VERSION}:
        raise ValueError("rollback release version is unsupported")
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
    if preserved.get("compose_chain"):
        chain_restores = []
        for item in preserved["compose_chain"]:
            backup = shlex.quote(item["backup_path"])
            chain_restores.append(
                f"test \"$(sha256sum {backup} | awk '{{print $1}}')\" = {shlex.quote(item['sha256'])}; "
                f"cp {backup} {shlex.quote(item['path'])}"
            )
        restore_remote_shell += "; " + "; ".join(chain_restores)
    rollback_compose = (
        f"{_compose_command(plan)} -f {shlex.quote(trusted_proxy_overlay)}"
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
    migration_contracts = _migration_contracts(release_version, candidate_migration_profile=candidate_migration_profile)
    payload = {
        "schema": ROLLBACK_SCHEMA,
        "release_version": release_version,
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
            **({"compose_chain": preserved["compose_chain"]} if preserved.get("compose_chain") else {}),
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
            **(
                {
                    "public_8443_reopen": reopen["operations"]["reopen"],
                    "public_8443_verify_reopened": reopen["operations"]["verify_reopened"],
                }
                if release_version == "2.2.2"
                else {}
            ),
        },
    }
    if release_version == release_226_tail.RELEASE_VERSION:
        payload.pop("public_8443_reopen_evidence")
        payload["provider_firewall_snapshot"] = reopen
        payload["firewall_unchanged"] = True
        payload["commands"].pop("database_cutover_rollback")
        # Only configuration and prebuilt images changed on this release path.
        # The old source directory was never replaced and must not be moved.
        restores = ["set -eu"]
        for item in preserved.get("configuration", []):
            backup = shlex.quote(item["backup_path"])
            restores.append(f'test "$(sha256sum {backup} | awk \'{{print $1}}\')" = {shlex.quote(item["sha256"])}')
            restores.append(f"cp {backup} {shlex.quote(item['path'])}")
            restores.append(f'test "$(sha256sum {shlex.quote(item["path"])} | awk \'{{print $1}}\')" = {shlex.quote(item["sha256"])}')
        if len(restores) == 1:
            payload["commands"].pop("restore_remote_shell")
        else:
            payload["commands"]["restore_remote_shell"] = (
                "sudo -n sh -c " + shlex.quote("; ".join(restores))
            )
        original_plan = dict(plan, compose_chain=preserved.get("compose_chain", plan.get("compose_chain", [])))
        old_compose = _compose_command(original_plan)
        prefix = f"cd {shlex.quote(server_dir)} && "
        payload["commands"]["restart_remote_shell"] = prefix + _docker_cmd(
            f"{old_compose} up -d --no-deps --no-build --pull never business_api projection_job_executor diagnostics_retention")
        previous_version = release_226_tail.PREVIOUS_VERSION
        if candidate_migration_profile is not None:
            previous = plan.get("previous_release_identity")
            if (not isinstance(previous, dict) or previous.get("release_version") not in CANDIDATE_059_PREVIOUS_VERSIONS
                    or previous.get("image_id") != rollback_image
                    or previous.get("package_and_readiness_verified") is not True
                    or set(previous.get("service_identity_sha256", {})) != set(_MANAGED_PRODUCTION_SERVICES)
                    or any(not re.fullmatch(r"[0-9a-f]{64}", str(value))
                           for value in previous["service_identity_sha256"].values())):
                raise RuntimeError("candidate rollback lacks verified previous process identity")
            previous_version = previous["release_version"]
            payload["candidate_migration_profile"] = candidate_migration_profile
            payload["previous_release_identity"] = dict(previous)
        payload["commands"]["old_database_ready"] = prefix + _business_ready_command(old_compose, previous_version)
        recovery = plan.get("database_recovery") or {}
        payload["database_recovery"] = dict(recovery)
        payload["ready"] = bool(recovery.get("clone_identity") and preserved.get("configuration"))
        payload["database_migrations"]["rollback_authority"] = "_restore_upgrade_maintenance: database cutback, verified configuration, old services, readiness, ingress last"
        payload["database_migrations"]["recovery_state"] = "clone_verified" if payload["ready"] else "not_prepared"
        payload["database_migrations"]["automatic_cutback_window"] = "only the active maintenance operation before public entry may reopen; this checkpoint is not current authorization to overwrite later user writes"
        payload["database_migrations"]["post_public_recovery"] = {
            "automatic": False,
            "preserve_current_database": True,
            "strategy": "forward_repair",
            "prerequisite": (
                "close ingress and stop every database client; preserve the current database, "
                "migrations through 086, leaf overrides, ledger decisions, original payment values, accepted edits and financial semantics; "
                "deploy a qualified compatible forward repair, rebuild and verify project views "
                "before reopening ingress"
            ),
            "forbidden": (
                "never replace post-public user writes with the pre-upgrade clone; "
                "never start the previous 2.3.4 image after accepting 2.4.0 writes, "
                "because it cannot preserve V2 ledger decisions, manual payment corrections and content-root protocols"
            ),
        }
        if candidate_migration_profile is not None:
            payload["database_migrations"]["post_public_recovery"] = {
                "automatic": False,
                "preserve_current_database": True,
                "prerequisite": (
                    "close public and source admission; keep the candidate API and executor in eager mode; "
                    "finish or cancel their retained jobs and verify no claimable internal materialization or deferred financial jobs; "
                    "complete a global eager rebuild and verify compatible packets for all active projects; "
                    "stop all clients, keep migration 059 and accepted edits, then restore the verified previous image and configuration; "
                    "verify old-process readiness and complete project reads before reopening admission"
                ),
                "forbidden": (
                    "never start the previous worker with unsettled deferred jobs or incomplete eager packets; "
                    "never replace post-public user writes with the pre-upgrade clone"
                ),
            }
    return payload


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


def _parse_deployed_services(
    stdout: str, *, expected_image_id: str, require_log_rotation: bool = True,
    expected_publication_mode: str | None = None,
    expected_scalar_edit_mode: str | None = None,
    expected_source_flow_deltas: str | None = None,
) -> dict[str, dict[str, Any]]:
    if expected_publication_mode is not None:
        _requested_publication_mode({"BUSINESS_PROJECT_PUBLICATION_MODE": expected_publication_mode})
    if expected_scalar_edit_mode is not None:
        _requested_scalar_edit_mode({"BUSINESS_PROJECT_PUBLICATION_MODE": expected_publication_mode or "eager",
                                     "BUSINESS_SCALAR_EDIT_MODE": expected_scalar_edit_mode})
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
        if not require_log_rotation:
            running = isinstance(state, dict) and state.get("Running") is True
        if not running:
            raise RuntimeError(f"deployed service is not running: {service}")
        container_id = str(payload.get("Id") or "").strip()
        image_id = str(payload.get("Image") or "").strip()
        if not container_id or image_id.lower() != approved_image:
            raise RuntimeError(f"deployed service readback is incomplete: {service}")
        host_config = payload.get("HostConfig")
        log_config = host_config.get("LogConfig") if isinstance(host_config, dict) else {}
        log_options = log_config.get("Config") if isinstance(log_config, dict) else {}
        if require_log_rotation and (
            not isinstance(log_config, dict)
            or log_config.get("Type") != "json-file"
            or not isinstance(log_options, dict)
            or log_options.get("max-size") != "10m"
            or str(log_options.get("max-file")) != "3"
        ):
            raise RuntimeError(f"deployed service log rotation is not 10m x 3: {service}")
        trusted_proxy_verified = False
        if expected_source_flow_deltas is not None and service in {"business_api", "projection_job_executor"}:
            entries = [row for row in (config.get("Env") or []) if isinstance(row, str)
                       and row.startswith("BUSINESS_SOURCE_FLOW_DELTAS=")]
            if entries != [f"BUSINESS_SOURCE_FLOW_DELTAS={expected_source_flow_deltas}"]:
                raise RuntimeError(f"{service} source FLOW delta environment readback is not exact")
        if expected_publication_mode is not None and service in {"business_api", "projection_job_executor"}:
            environment = config.get("Env") if isinstance(config, dict) else None
            modes = [row for row in (environment if isinstance(environment, list) else [])
                     if isinstance(row, str) and row.startswith("BUSINESS_PROJECT_PUBLICATION_MODE=")]
            if modes != [f"BUSINESS_PROJECT_PUBLICATION_MODE={expected_publication_mode}"]:
                raise RuntimeError(f"{service} publication mode environment readback is not exact")
        if expected_scalar_edit_mode is not None and service in {"business_api", "projection_job_executor"}:
            environment = config.get("Env") if isinstance(config, dict) else None
            modes = [row for row in (environment if isinstance(environment, list) else [])
                     if isinstance(row, str) and row.startswith("BUSINESS_SCALAR_EDIT_MODE=")]
            if modes != [f"BUSINESS_SCALAR_EDIT_MODE={expected_scalar_edit_mode}"]:
                raise RuntimeError(f"{service} scalar edit mode environment readback is not exact")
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
            "log_rotation": {
                "driver": str(log_config.get("Type") or "") if isinstance(log_config, dict) else "",
                "max-size": str(log_options.get("max-size") or "") if isinstance(log_options, dict) else "",
                "max-file": str(log_options.get("max-file") or "") if isinstance(log_options, dict) else "",
            },
            "trusted_proxy_verified": trusted_proxy_verified,
            **({"source_flow_deltas": expected_source_flow_deltas}
               if expected_source_flow_deltas is not None and service in {"business_api", "projection_job_executor"} else {}),
            **({"scalar_edit_mode": expected_scalar_edit_mode}
               if expected_scalar_edit_mode is not None and service in {"business_api", "projection_job_executor"} else {}),
            **({"publication_mode": expected_publication_mode}
               if expected_publication_mode is not None and service in {"business_api", "projection_job_executor"} else {}),
            **(
                {
                    "compose_config_files": str(labels.get("com.docker.compose.project.config_files") or ""),
                    "compose_working_dir": str(labels.get("com.docker.compose.project.working_dir") or ""),
                }
                if not require_log_rotation else {}
            ),
        }
    if set(services) != expected:
        raise RuntimeError("container readback did not cover all managed services")
    return services


def _database_recovery_names(run_token: str) -> tuple[str, str]:
    """Only task-owned names are accepted; postgres/template1 are never generated."""
    if not isinstance(run_token, str) or not re.fullmatch(r"[a-z0-9]{12,24}", run_token):
        raise ValueError("database recovery token must be 12-24 lowercase letters or digits")
    return f"costflow_230_rollback_{run_token}", f"costflow_230_failed_{run_token}"


def _database_metadata_rows_sql() -> str:
    # Values remain inside PostgreSQL. Only a digest of settings/ACL/comment leaves it.
    return """select d.oid, d.datname, d.datallowconn, d.datdba,
 encode(sha256(convert_to(jsonb_build_object(
  'properties', to_jsonb(d)-array['oid','datname','datallowconn','datfrozenxid','datminmxid','datacl'],
  'acl_is_null', d.datacl is null,
  'acl', coalesce((select jsonb_agg(jsonb_build_array(a.grantor,a.grantee,a.privilege_type,a.is_grantable)
    order by a.grantor,a.grantee,a.privilege_type,a.is_grantable)
    from aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) a), '[]'::jsonb),
  'settings', coalesce((select jsonb_agg(jsonb_build_array(s.setrole,s.setconfig) order by s.setrole)
    from pg_db_role_setting s where s.setdatabase=d.oid), '[]'::jsonb),
  'comment', shobj_description(d.oid,'pg_database'),
  'labels', coalesce((select jsonb_agg(jsonb_build_array(s.provider,s.label) order by s.provider)
    from pg_shseclabel s where s.classoid='pg_database'::regclass and s.objoid=d.oid), '[]'::jsonb)
 )::text,'UTF8')),'hex') as metadata_sha256
 from pg_database d"""


def _database_worker_json_sql(alias: str = "a") -> str:
    if alias != "a":
        raise ValueError("unsupported database activity alias")
    return """jsonb_build_object('pid',a.pid,'usesysid',a.usesysid::bigint,
 'backend_start',to_char(a.backend_start at time zone 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.US'),
 'backend_type',a.backend_type,'application_name',a.application_name)"""


def _database_recovery_capture_sql(database: str = "postgres") -> str:
    """Read safe identity from template1. No config/ACL/query text is returned."""
    if database != "postgres" and not re.fullmatch(r"costflow_230_(rollback|failed)_[a-z0-9]{12,24}", database):
        raise ValueError("unsupported recovery database name")
    worker = _database_worker_json_sql()
    return f"""with identities as ({_database_metadata_rows_sql()})
 select jsonb_build_object('database',i.datname,'oid',i.oid::bigint,'owner_oid',i.datdba::bigint,
  'datallowconn',i.datallowconn,'metadata_sha256',i.metadata_sha256,
  'control_database',current_database(),'server_version_num',current_setting('server_version_num')::int,
  'control_superuser',(select rolsuper from pg_roles where rolname=current_user),
  'slots',(select count(*) from pg_replication_slots where datoid=i.oid),
  'subscriptions',(select count(*) from pg_subscription where subdbid=i.oid),
  'prepared',(select count(*) from pg_prepared_xacts where database=i.datname),
  'workers',coalesce((select jsonb_agg({worker} order by a.pid) from pg_stat_activity a
    where a.datid=i.oid and ((a.backend_type='pg_cron launcher' and a.application_name='pg_cron scheduler')
     or (a.backend_type='pg_net 0.14.0 worker' and a.application_name='pg_net 0.14.0'))),'[]'::jsonb),
  'unknown_backends',(select count(*) from pg_stat_activity a where a.datid=i.oid
    and not coalesce(((a.backend_type='pg_cron launcher' and a.application_name='pg_cron scheduler')
     or (a.backend_type='pg_net 0.14.0 worker' and a.application_name='pg_net 0.14.0')),false)))
 from identities i where i.datname='{database}';\n"""


def _parse_database_recovery_identity(stdout: str) -> dict[str, Any]:
    try:
        value = json.loads(stdout.strip())
    except (ValueError, TypeError) as exc:
        raise ValueError("database recovery identity is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("database recovery identity must be an object")
    database = value.get("database")
    if database != "postgres" and not re.fullmatch(r"costflow_230_(rollback|failed)_[a-z0-9]{12,24}", str(database)):
        raise ValueError("database recovery identity name mismatch")
    for key in ("oid", "owner_oid"):
        if type(value.get(key)) is not int or not 0 < value[key] < 2**32:
            raise ValueError("database recovery identity OID is invalid")
    if value.get("control_database") != "template1" or value.get("control_superuser") is not True:
        raise ValueError("database recovery requires a superuser connected to template1")
    if value.get("server_version_num") != 150008 or type(value.get("datallowconn")) is not bool:
        raise ValueError("database recovery requires the rehearsed PostgreSQL 15.8 identity")
    for key in ("slots", "subscriptions", "prepared", "unknown_backends"):
        if type(value.get(key)) is not int or value[key] != 0:
            raise ValueError("database recovery has an unsupported connection or replication state")
    digest = _clean_sha256(value.get("metadata_sha256"), field="database metadata")
    workers = value.get("workers")
    if not isinstance(workers, list) or len(workers) > 2:
        raise ValueError("database worker identity list is invalid")
    seen: set[str] = set()
    seen_pids: set[int] = set()
    for worker in workers:
        if not isinstance(worker, dict) or set(worker) != {"pid", "usesysid", "backend_start", "backend_type", "application_name"}:
            raise ValueError("database worker identity fields are invalid")
        pair = (worker["backend_type"], worker["application_name"])
        if pair not in {("pg_cron launcher", "pg_cron scheduler"), ("pg_net 0.14.0 worker", "pg_net 0.14.0")}:
            raise ValueError("database worker identity is unsupported")
        for key in ("pid", "usesysid"):
            if type(worker[key]) is not int or not 0 < worker[key] < 2**32:
                raise ValueError("database worker numeric identity is invalid")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}", str(worker["backend_start"])):
            raise ValueError("database worker start identity is invalid")
        if worker["backend_type"] in seen or worker["pid"] in seen_pids:
            raise ValueError("database worker identity is duplicated")
        seen.add(worker["backend_type"])
        seen_pids.add(worker["pid"])
    return {key: value[key] for key in (
        "database", "oid", "owner_oid", "datallowconn", "control_database", "control_superuser",
        "server_version_num", "slots", "subscriptions", "prepared", "unknown_backends", "workers"
    )} | {"metadata_sha256": digest}


def _database_recovery_guard_sql(identity: Mapping[str, Any], *, require_allowconn: bool) -> str:
    # All interpolated inputs were validated by _parse_database_recovery_identity.
    workers = json.dumps(identity["workers"], ensure_ascii=True).replace("'", "''")
    return f"""do $guard$
 begin
  if current_database()<>'template1' or current_setting('server_version_num')::int<>150008
    or not (select rolsuper from pg_roles where rolname=current_user) then
   raise exception 'database recovery control identity mismatch';
  end if;
  if not exists(select 1 from costflow_recovery_identity where datname='{identity['database']}'
    and oid={identity['oid']} and datdba={identity['owner_oid']}
    and datallowconn={'true' if require_allowconn else 'false'}
    and metadata_sha256='{identity['metadata_sha256']}') then
   raise exception 'database recovery source identity changed';
  end if;
  if exists(select 1 from pg_replication_slots where datoid={identity['oid']})
    or exists(select 1 from pg_subscription where subdbid={identity['oid']})
    or exists(select 1 from pg_prepared_xacts where database='{identity['database']}') then
   raise exception 'database recovery replication or prepared state is unsupported';
  end if;
  perform pg_stat_clear_snapshot();
  if exists(select 1 from pg_stat_activity a where a.datid={identity['oid']}
    and not '{workers}'::jsonb @> jsonb_build_array({_database_worker_json_sql()})) then
   raise exception 'database recovery encountered an unknown backend';
  end if;
 end $guard$;\n"""


def _database_close_connections_sql(identity: Mapping[str, Any]) -> str:
    workers = json.dumps(identity["workers"], ensure_ascii=True).replace("'", "''")
    return f"""alter database {identity['database']} allow_connections false;
do $quiesce$
declare target record; deadline timestamptz := clock_timestamp()+interval '30 seconds';
begin
 perform pg_stat_clear_snapshot();
 if exists(select 1 from pg_stat_activity a where a.datid={identity['oid']}
   and not '{workers}'::jsonb @> jsonb_build_array({_database_worker_json_sql()})) then
  raise exception 'database recovery encountered an unknown backend after fencing';
 end if;
 for target in select a.pid from pg_stat_activity a where a.datid={identity['oid']}
   and '{workers}'::jsonb @> jsonb_build_array({_database_worker_json_sql()}) loop
  if not pg_terminate_backend(target.pid,10000) then
   raise exception 'database recovery worker did not terminate';
  end if;
 end loop;
 loop
  perform pg_stat_clear_snapshot();
  exit when not exists(select 1 from pg_stat_activity where datid={identity['oid']});
  if clock_timestamp()>deadline then raise exception 'database recovery did not reach zero backends'; end if;
  perform pg_sleep(0.1);
 end loop;
 if exists(select 1 from pg_prepared_xacts where database='{identity['database']}') then
  raise exception 'database recovery encountered a prepared transaction';
 end if;
end $quiesce$;\n"""


def _database_clone_sql(*, run_token: str, source_identity: Mapping[str, Any]) -> str:
    """One psql -X -qAt -v ON_ERROR_STOP=1 session on template1; no DROP/reopen.

    CREATE DATABASE requires autocommit, hence the single bounded \\gexec.
    The caller must keep all nine application entry points stopped throughout.
    The pinned PostgreSQL 15.8 FILE_COPY strategy bounds clone WAL growth; its
    checkpoints are acceptable while these entry points are already quiesced.
    """
    rollback, failed = _database_recovery_names(run_token)
    source = _parse_database_recovery_identity(json.dumps(dict(source_identity)))
    if source["database"] != "postgres" or not source["datallowconn"]:
        raise ValueError("database clone requires the open, pre-upgrade postgres identity")
    return "\\set ON_ERROR_STOP on\n" + f"""set statement_timeout='120s';
set lock_timeout='5s';
create temporary view costflow_recovery_identity as {_database_metadata_rows_sql()};
""" + _database_recovery_guard_sql(source, require_allowconn=True) + f"""do $preflight$
begin
 if exists(select 1 from pg_database where datname in ('{rollback}','{failed}')) then
  raise exception 'database recovery task name already exists';
 end if;
 if exists(select 1 from pg_database d, lateral aclexplode(d.datacl) a
   where d.oid={source['oid']} and a.grantor<>d.datdba)
   or exists(select 1 from pg_database where oid={source['oid']} and datistemplate)
   or exists(select 1 from pg_shseclabel where classoid='pg_database'::regclass and objoid={source['oid']}) then
  raise exception 'database recovery ACL chain or database labels are unsupported';
 end if;
end $preflight$;
create temporary table costflow_recovery_database as select * from pg_database where oid={source['oid']};
create temporary table costflow_recovery_settings as select * from pg_db_role_setting where setdatabase={source['oid']};
create temporary table costflow_recovery_comment as select shobj_description({source['oid']},'pg_database') as comment;
""" + _database_close_connections_sql(source) + f"""select format('create database %I with template postgres strategy file_copy owner %I connection limit %s allow_connections false is_template false',
 '{rollback}',pg_get_userbyid(datdba),datconnlimit) from costflow_recovery_database
\\gexec
begin;
-- Session-local protection prevents copied configuration values entering statement logs/statistics.
set local log_statement='none';
set local log_min_error_statement='panic';
set local log_min_duration_statement=-1;
set local log_min_duration_sample=-1;
set local log_transaction_sample_rate=0;
set local pgaudit.log='none';
set local pg_stat_statements.track='none';
set local auto_explain.log_min_duration=-1;
do $metadata$
declare original record; entry record; setting text; setting_name text; setting_value text;
        previous_setting text; list_setting boolean; command text;
begin
 select * into strict original from costflow_recovery_database;
 if original.datacl is not null then
  execute format('set local role %I',pg_get_userbyid(original.datdba));
  execute format('revoke all on database %I from public', '{rollback}');
  execute format('revoke all on database %I from %I', '{rollback}',pg_get_userbyid(original.datdba));
  for entry in select * from aclexplode(original.datacl) order by grantor,grantee,privilege_type,is_grantable loop
   execute format('grant %s on database %I to %s%s',entry.privilege_type,'{rollback}',
    case when entry.grantee=0 then 'public' else quote_ident(pg_get_userbyid(entry.grantee)) end,
    case when entry.is_grantable then ' with grant option' else '' end);
  end loop;
  reset role;
 end if;
 for entry in select * from costflow_recovery_settings order by setrole loop
  foreach setting in array entry.setconfig loop
   setting_name:=split_part(setting,'=',1);
   setting_value:=substr(setting,length(setting_name)+2);
   -- Only LIST_QUOTE settings need FROM CURRENT. Scalar settings retain their
   -- stored text (for example 1000 rather than the normalized 1s), and cannot
   -- change this session's audit/error-log protection during replay.
   list_setting:=setting_name in ('search_path','temp_tablespaces','session_preload_libraries','local_preload_libraries');
   if list_setting then
    previous_setting:=current_setting(setting_name);
    perform set_config(setting_name,setting_value,true);
   end if;
   if entry.setrole=0 then
    command:=format('alter database %I set %I','{rollback}',setting_name);
   else
    command:=format('alter role %I in database %I set %I',pg_get_userbyid(entry.setrole),'{rollback}',setting_name);
   end if;
   if list_setting then
    execute command || ' from current';
    perform set_config(setting_name,previous_setting,true);
   else
    execute command || format(' to %L',setting_value);
   end if;
  end loop;
 end loop;
 execute format('comment on database %I is %L','{rollback}',(select comment from costflow_recovery_comment));
 if not exists(select 1 from costflow_recovery_identity where datname='{rollback}'
   and oid<>{source['oid']} and not datallowconn and metadata_sha256='{source['metadata_sha256']}') then
  raise exception 'database recovery clone metadata mismatch';
 end if;
exception when others then
 raise exception 'database recovery metadata replay failed';
end $metadata$;
commit;
""" + _database_recovery_capture_sql(rollback)


def _database_cutback_sql(*, run_token: str, source_identity: Mapping[str, Any],
                          clone_identity: Mapping[str, Any], public_entry_reopened: bool = False,
                          current_source_identity: Mapping[str, Any] | None = None) -> str:
    """Return an atomic name swap, keeping the failed database and its data."""
    if public_entry_reopened is not False:
        raise ValueError("automatic database cutback is forbidden after public entry reopens")
    rollback, failed = _database_recovery_names(run_token)
    source = _parse_database_recovery_identity(json.dumps(dict(source_identity)))
    clone = _parse_database_recovery_identity(json.dumps(dict(clone_identity)))
    current = _parse_database_recovery_identity(json.dumps(dict(current_source_identity or source_identity)))
    if source["database"] != "postgres" or clone["database"] != rollback or source["oid"] == clone["oid"]:
        raise ValueError("database cutback name or OID binding mismatch")
    if clone["datallowconn"] or clone["workers"] or source["metadata_sha256"] != clone["metadata_sha256"]:
        raise ValueError("database cutback clone is not the protected pre-upgrade identity")
    if any(current[key] != source[key] for key in ("database", "oid", "owner_oid")):
        raise ValueError("database cutback current source identity mismatch")
    # Source metadata can change during migrations; source OID/owner remain mandatory.
    return "\\set ON_ERROR_STOP on\n" + f"""set statement_timeout='120s';
set lock_timeout='5s';
create temporary view costflow_recovery_identity as {_database_metadata_rows_sql()};
""" + _database_recovery_guard_sql(clone, require_allowconn=False) + _database_recovery_guard_sql(
        current, require_allowconn=current["datallowconn"]
    ) + f"""do $source$
begin
 if not exists(select 1 from pg_database where datname='postgres' and oid={source['oid']} and datdba={source['owner_oid']})
   or exists(select 1 from pg_database where datname='{failed}') then
  raise exception 'database cutback source identity or destination changed';
 end if;
 if exists(select 1 from pg_replication_slots where datoid={source['oid']})
   or exists(select 1 from pg_subscription where subdbid={source['oid']}) then
  raise exception 'database cutback replication state is unsupported';
 end if;
end $source$;
""" + _database_close_connections_sql(current) + f"""begin;
alter database postgres rename to {failed};
alter database {rollback} rename to postgres;
do $readback$
begin
 if not exists(select 1 from pg_database where datname='{failed}' and oid={source['oid']} and not datallowconn)
   or not exists(select 1 from costflow_recovery_identity where datname='postgres' and oid={clone['oid']}
    and not datallowconn and metadata_sha256='{source['metadata_sha256']}') then
  raise exception 'database cutback OID or metadata readback failed';
 end if;
end $readback$;
commit;
alter database postgres allow_connections {'true' if source['datallowconn'] else 'false'};
""" + _database_recovery_capture_sql()


def _source_contract_preparation() -> dict[str, Any]:
    """Version-independent preparation only, never an executable deploy plan.

    Keep the release whitelist and existing migration executor unchanged until
    the exact release identity is reviewed. In particular, this is not a new
    candidate_migration_profile accepted by the CLI.
    """
    from phase9_shadow_gate import discover_migrations

    from business_api.source_contract_schema import (
        PROFILE,
        migration_contracts,
        schema_readback_sql,
    )

    baseline = discover_migrations(ROOT)
    expected = tuple(f"{n:03d}" for n in range(13, 87)) + ("090",)
    if tuple(item.version for item in baseline) != expected:
        raise ValueError("source contract preparation requires the reviewed 090 baseline")
    contracts = migration_contracts(ROOT)
    return {
        "schema": "costflow.source_contract_release_preparation.v1",
        "profile": PROFILE,
        "ready": False,
        "release_authorized": False,
        "release_version": None,
        "reason": "contract_profile_production_wiring_and_real_qualification_pending",
        "server_migration_profile": PROFILE,
        "desktop_release_version": None,
        "baseline": [dict(version=item.version, filename=item.filename,
                          ledger_sha256=item.sha256) for item in baseline],
        "migrations": [{key: item[key] for key in
                        ("version", "filename", "raw_sha256", "ledger_sha256")}
                       for item in contracts],
        "database_migration": {"version": contracts[-1]["version"],
                               "filename": contracts[-1]["filename"]},
        "schema_readback_sql": schema_readback_sql(),
        "ledger_readback_sql": (
            "select migration_version,filename,sha256 from public.phase9_shadow_migrations "
            "order by migration_version"
        ),
        "rollback": {"strategy": "retain_additive_schema_and_verify_recovery_image",
                     "destructive_down_migration": False,
                     "qualified": False},
        "scheduler_093": {"included": False, "activation_authorized": False},
    }


def _migration_contracts(
    release_version: str = "2.2.2", *, candidate_migration_profile: str | None = None,
) -> tuple[dict[str, str], ...]:
    _validate_candidate_profile(candidate_migration_profile, release_version)
    # This is the server deployment chain (currently 2.4.6), not the desktop
    # client's version. A client-only update grants no new database migration.
    if release_version not in {"2.2.2", "2.3.4", release_226_tail.RELEASE_VERSION}:
        raise ValueError("unsupported release migration version")
    contracts: list[dict[str, str]] = []
    paths = MIGRATION_PATHS
    if candidate_migration_profile is not None:
        paths = (("059", ROOT / "business_api" / "sql" / CANDIDATE_059_FILENAME),)
    elif release_version in {"2.3.4", release_226_tail.RELEASE_VERSION}:
        from phase9_shadow_gate import discover_migrations

        ceiling = 86 if release_version == release_226_tail.RELEASE_VERSION else 60
        paths = tuple((item.version, ROOT / "business_api" / "sql" / item.filename)
                      for item in discover_migrations(ROOT) if "045" <= item.version <= f"{ceiling:03d}")
        if tuple(version for version, _path in paths) != tuple(f"{number:03d}" for number in range(45, ceiling + 1)):
            raise ValueError("release migration catalog is incomplete")
    for version, path in paths:
        raw = path.read_bytes()
        if candidate_migration_profile is not None and "\r" in raw.decode("utf-8").replace("\r\n", "\n"):
            raise ValueError("candidate migration contains a lone carriage return")
        canonical = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        if candidate_migration_profile is not None and hashlib.sha256(canonical.encode()).hexdigest() != CANDIDATE_059_SHA256:
            raise ValueError("candidate migration canonical identity mismatch")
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


def _candidate_059_schema_checks() -> dict[str, str]:
    """Exact additive shape and the retained 036 writer/reader security contract."""
    relation = "'public.business_project_rollup_snapshot_rows'::regclass"
    checks = {}
    for name, sql_type in (("input_proof", "jsonb"), ("input_hash", "text")):
        checks[f"seal.{name}"] = f"""exists (
select 1 from pg_attribute where attrelid={relation} and attname='{name}' and not attisdropped
 and format_type(atttypid,atttypmod)='{sql_type}' and not attnotnull and not atthasdef
 and attidentity='' and attgenerated='')"""
    definition = (
        "CHECK ((((input_proof IS NULL) AND (input_hash IS NULL)) OR "
        "((input_proof IS NOT NULL) AND (input_hash IS NOT NULL) AND "
        "(jsonb_typeof(input_proof) = 'object'::text) AND (input_hash ~ '^[0-9a-f]{64}$'::text))))"
    )
    checks["seal.validated_pair"] = f"""exists (
select 1 from pg_constraint where conrelid={relation} and conname='project_financial_input_seal_shape'
 and contype='c' and convalidated and conislocal and coninhcount=0 and not connoinherit
 and pg_get_constraintdef(oid,false)='{definition.replace("'", "''")}')"""
    checks["seal.legacy_primary_key"] = f"""exists (
select 1 from pg_constraint c where c.conrelid={relation} and c.contype='p' and c.convalidated
 and c.conkey=array[(select attnum from pg_attribute where attrelid=c.conrelid and attname='output_revision'),
 (select attnum from pg_attribute where attrelid=c.conrelid and attname='org_id'),
 (select attnum from pg_attribute where attrelid=c.conrelid and attname='project_id')])"""
    checks["seal.legacy_scope_index"] = f"""exists (
select 1 from pg_index i join pg_class index_relation on index_relation.oid=i.indexrelid
 join pg_am am on am.oid=index_relation.relam
 where i.indrelid={relation} and index_relation.relname='business_project_rollup_snapshot_scope_idx'
 and i.indisvalid and i.indisready and not i.indisunique and i.indpred is null and i.indexprs is null
 and i.indnkeyatts=3 and i.indnatts=3 and am.amname='btree'
 and array(select unnest(i.indkey))=array[
 (select attnum from pg_attribute where attrelid=i.indrelid and attname='org_id'),
 (select attnum from pg_attribute where attrelid=i.indrelid and attname='output_revision'),
 (select attnum from pg_attribute where attrelid=i.indrelid and attname='project_id')])"""
    checks["seal.retained_security"] = f"""exists (
select 1 from pg_class r join pg_policy p on p.polrelid=r.oid
 where r.oid={relation} and r.relrowsecurity and not r.relforcerowsecurity
 and p.polname='costflow_business_project_rollup_snapshots' and p.polcmd='*' and p.polpermissive
 and p.polroles=array[(select oid from pg_roles where rolname='costflow_business')]
 and pg_get_expr(p.polqual,p.polrelid)='true' and pg_get_expr(p.polwithcheck,p.polrelid)='true'
 and (select count(*) from pg_policy where polrelid=r.oid)=1
 and has_table_privilege('costflow_business',r.oid,'SELECT')
 and has_table_privilege('costflow_business',r.oid,'INSERT')
 and has_table_privilege('costflow_business',r.oid,'DELETE')
 and not has_table_privilege('costflow_business',r.oid,'UPDATE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_any_column_privilege('costflow_business',r.oid,'UPDATE,REFERENCES')
 and not has_table_privilege('anon',r.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_any_column_privilege('anon',r.oid,'SELECT,INSERT,UPDATE,REFERENCES')
 and not has_table_privilege('authenticated',r.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_any_column_privilege('authenticated',r.oid,'SELECT,INSERT,UPDATE,REFERENCES')
 and not exists (select 1 from aclexplode(r.relacl) acl where acl.grantee=0)
 and not exists (select 1 from pg_attribute a cross join lateral aclexplode(a.attacl) acl
                 where a.attrelid=r.oid and acl.grantee=0))"""
    return checks


def _candidate_059_migration_sql(contracts: tuple[dict[str, str], ...]) -> str:
    """Apply only the fixed candidate to a complete 058 ledger, atomically."""
    from phase9_shadow_gate import MIGRATION_LOCK_KEY, discover_migrations

    expected_contracts = _migration_contracts(
        release_226_tail.RELEASE_VERSION, candidate_migration_profile=CANDIDATE_059_PROFILE,
    )
    if contracts != expected_contracts:
        raise ValueError("candidate requires the exact canonical migration 059")
    catalog = [item for item in discover_migrations(ROOT) if "013" <= item.version <= "058"]
    if tuple(item.version for item in catalog) != tuple(f"{number:03d}" for number in range(13, 59)):
        raise ValueError("candidate baseline migration catalog is incomplete")
    identities = []
    for item in catalog:
        hashes = ",".join("'" + value + "'" for value in (item.sha256, *item.compatible_sha256))
        identities.append(f"('{item.version}','{item.filename}',array[{hashes}]::text[])")
    contract = contracts[0]
    identities.append(f"('059','{CANDIDATE_059_FILENAME}',array['{CANDIDATE_059_SHA256}']::text[])")
    checks = _candidate_059_schema_checks()
    retained = " and ".join(f"({checks[key]})" for key in (
        "seal.legacy_primary_key", "seal.legacy_scope_index", "seal.retained_security",
    ))
    verified = " and ".join(f"({value})" for value in checks.values())
    return f"""
begin;
set local lock_timeout='2s';
set local statement_timeout='600s';
select pg_advisory_xact_lock({MIGRATION_LOCK_KEY});
do $costflow_candidate_fence$
declare targets text;
begin
 select string_agg(format('%I.%I',n.nspname,c.relname),',' order by c.relname) into targets
 from pg_class c join pg_namespace n on n.oid=c.relnamespace
 where n.nspname='public' and c.relkind in ('r','p');
 if targets is not null then execute 'lock table ' || targets || ' in share row exclusive mode'; end if;
end $costflow_candidate_fence$;
do $costflow_candidate_059$
begin
 if exists (
   with expected(version,filename,hashes) as (values {','.join(identities)})
   select 1 from public.phase9_shadow_migrations observed full join expected
    on expected.version=observed.migration_version
   where (observed.migration_version>='013' and expected.version is null)
      or (expected.version<='058' and observed.migration_version is null)
      or (observed.migration_version is not null and expected.version is not null
          and (observed.filename<>expected.filename or not observed.sha256=any(expected.hashes)))
 ) then raise exception 'candidate baseline or migration ledger identity mismatch'; end if;
 if not ({retained}) then raise exception 'candidate retained authority structure mismatch'; end if;
 if not exists(select 1 from public.phase9_shadow_migrations where migration_version='059') then
   if exists(select 1 from pg_attribute where attrelid='public.business_project_rollup_snapshot_rows'::regclass
             and attname in ('input_proof','input_hash') and not attisdropped)
      or exists(select 1 from pg_constraint where conrelid='public.business_project_rollup_snapshot_rows'::regclass
                and conname='project_financial_input_seal_shape') then
     raise exception 'candidate has unrecorded partial schema';
   end if;
   execute $costflow_059_body${contract['sql']}$costflow_059_body$;
   insert into public.phase9_shadow_migrations(migration_version,filename,sha256)
     values('059','{CANDIDATE_059_FILENAME}','{CANDIDATE_059_SHA256}');
 end if;
 if not ({verified}) then raise exception 'candidate seal structure or security mismatch'; end if;
end $costflow_candidate_059$;
commit;
"""


def _upgrade_migration_sql(contracts: tuple[dict[str, str], ...]) -> str:
    """Validate the whole installed ledger before any DDL; safely resume a retry."""
    from phase9_shadow_gate import MIGRATION_LOCK_KEY, discover_migrations

    current = contracts == _migration_contracts(release_226_tail.RELEASE_VERSION)
    if not current and contracts != _migration_contracts("2.3.4"):
        raise ValueError("upgrade requires the exact canonical release migration catalog")
    ceiling, baseline = ("086", "060") if current else ("060", "044")
    catalog = tuple(item for item in discover_migrations(ROOT) if item.version <= ceiling)
    expected = []
    for migration in catalog:
        hashes = ",".join("'" + value + "'" for value in (migration.sha256, *migration.compatible_sha256))
        expected.append(f"('{migration.version}','{migration.filename}',array[{hashes}]::text[])")
    identities = ",\n".join(expected)
    statements = ["begin;", "set local lock_timeout='2s';", "set local statement_timeout='600s';",
                  f"select pg_advisory_xact_lock({MIGRATION_LOCK_KEY});", f"""
do $costflow_preflight$
begin
  if exists (
    with expected(version,filename,hashes) as (values {identities})
    select 1 from public.phase9_shadow_migrations observed full join expected
      on expected.version=observed.migration_version
    where (observed.migration_version>='013' and expected.version is null)
       or (expected.version<='{baseline}' and observed.migration_version is null)
       or (observed.migration_version is not null and expected.version is not null
           and (observed.filename<>expected.filename or not observed.sha256=any(expected.hashes)))
  ) then
    raise exception 'installed migration ledger identity mismatch';
  end if;
end $costflow_preflight$;
do $costflow_write_fence$
declare targets text;
begin
  select string_agg(format('%I.%I',n.nspname,c.relname),',' order by c.relname)
    into targets from pg_class c join pg_namespace n on n.oid=c.relnamespace
    where n.nspname='public' and c.relkind in ('r','p');
  if targets is not null then execute 'lock table ' || targets || ' in share row exclusive mode'; end if;
end $costflow_write_fence$;
"""]
    for contract in contracts:
        sql = contract["sql"]
        if "$costflow_migration_body$" in sql:
            raise ValueError("migration SQL conflicts with its execution delimiter")
        statements.append(f"""
do $costflow_apply$
begin
  if not exists(select 1 from public.phase9_shadow_migrations where migration_version='{contract['version']}') then
    execute $costflow_migration_body${sql}$costflow_migration_body$;
    insert into public.phase9_shadow_migrations(migration_version,filename,sha256)
      values('{contract['version']}','{contract['filename']}','{contract['ledger_sha256']}');
  end if;
end $costflow_apply$;
""")
    statements.append("commit;")
    return "\n".join(statements)


def _restore_legacy_terminal_coverage_sql() -> str:
    """Restore v8's arrays from current facts, without reverting later writes.

    Call only in a separately controlled maintenance window with all writers
    stopped. The schema and deduplicated data remain available for re-upgrade.
    """
    return """
begin;
set local lock_timeout='2s';
set local statement_timeout='600s';
lock table public.business_project_runtime_snapshots,
           public.business_project_terminal_coverage in share row exclusive mode;
do $costflow_coverage_restore$
begin
  if exists (
    select 1 from public.business_project_runtime_snapshots snapshot
    left join public.business_project_terminal_coverage coverage
      on coverage.org_id=snapshot.org_id and coverage.content_hash=snapshot.terminal_coverage_hash
    where snapshot.terminal_coverage_hash is not null and coverage.content_hash is null
  ) then raise exception 'terminal coverage restore has an unresolved reference'; end if;
end $costflow_coverage_restore$;
update public.business_project_runtime_snapshots snapshot
set included_terminal_jobs=coverage.job_ids
from public.business_project_terminal_coverage coverage
where coverage.org_id=snapshot.org_id and coverage.content_hash=snapshot.terminal_coverage_hash
  and snapshot.included_terminal_jobs is distinct from coverage.job_ids;
commit;
"""


def _migration_apply_command(contracts: tuple[dict[str, str], ...]) -> str:
    if contracts and contracts[0]["version"] == "059":
        _candidate_059_migration_sql(contracts)
    elif contracts != _migration_contracts():
        _upgrade_migration_sql(contracts)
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
    if contracts and contracts[0]["version"] == "059":
        transaction = _candidate_059_migration_sql(contracts)
    else:
        transaction = (_upgrade_migration_sql(contracts) if contracts and contracts[0]["version"] == "045"
                       else "begin;\n" + "\n".join(migration_sql) + "\ncommit;\n")
    encoded = base64.b64encode(transaction.encode("utf-8")).decode("ascii")
    return (
        "set -eu; "
        f"printf %s {shlex.quote(encoded)} | base64 -d | "
        + _docker_cmd(
            "exec -i supabase-db psql -X -v ON_ERROR_STOP=1 -U supabase_admin -d postgres"
        )
    )


def _leaf_override_schema_checks() -> dict[str, str]:
    """Verify the actual 060 column and validated object constraint."""
    relation = "'public.split_rows'::regclass"
    return {
        "leaf.override_column": f"""exists (
select 1 from pg_attribute a join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
where a.attrelid={relation} and a.attname='leaf_overrides_json' and not a.attisdropped
 and format_type(a.atttypid,a.atttypmod)='text' and a.attnotnull
 and a.attidentity='' and a.attgenerated='' and pg_get_expr(d.adbin,d.adrelid)='''{{}}''::text')""",
        "leaf.validated_object": f"""exists (
select 1 from pg_constraint where conrelid={relation} and conname='split_leaf_overrides_object'
 and contype='c' and convalidated and conislocal and coninhcount=0 and not connoinherit
 and pg_get_constraintdef(oid,false)=
 'CHECK ((jsonb_typeof((leaf_overrides_json)::jsonb) = ''object''::text))')""",
    }


def _v2_schema_checks() -> dict[str, str]:
    """Read back the final 086 shape, including V2 authority and cache fences."""
    tables = {
        "business_flow_leaf_financial_fingerprints": ("costflow_flow_leaf_financial_fingerprints", "SELECT,INSERT,UPDATE,DELETE"),
        "business_source_content_fingerprints": ("costflow_source_content_fingerprints", "SELECT,INSERT,UPDATE,DELETE"),
        "business_project_financial_versions": ("financial_versions_local", "SELECT,INSERT"),
        "business_project_financial_heads": ("financial_heads_local", "SELECT,INSERT,UPDATE,DELETE"),
        "business_project_financial_publications": ("financial_publications_local", "SELECT,INSERT"),
        "business_project_financial_seals": ("financial_seals_local", "SELECT,INSERT"),
        "business_project_financial_presentations": ("financial_presentations_local", "SELECT,INSERT"),
        "business_event_scope_heads": ("event_scope_heads_local", "SELECT,INSERT,UPDATE"),
        "business_project_content_heads": ("project_content_heads_local", "SELECT,INSERT,UPDATE,DELETE"),
        "business_project_content_nodes": ("project_content_nodes_local", "SELECT,INSERT,UPDATE,DELETE"),
        "business_flow_content_heads": ("flow_content_heads_local", "SELECT,INSERT,UPDATE,DELETE"),
        "business_flow_content_nodes": ("flow_content_nodes_local", "SELECT,INSERT,UPDATE,DELETE"),
        "business_source_flow_preparations": ("source_flow_preparations_local", "SELECT,INSERT,DELETE"),
    }
    checks = {}
    privileges = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    for table, (policy, allowed) in tables.items():
        grants = " and ".join(
            ("" if privilege in allowed.split(",") else "not ")
            + f"has_table_privilege('costflow_business',r.oid,'{privilege}')"
            for privilege in privileges
        )
        for privilege in ("INSERT", "UPDATE", "REFERENCES"):
            if privilege not in allowed.split(","):
                grants += f" and not has_any_column_privilege('costflow_business',r.oid,'{privilege}')"
        checks[f"v2.security.{table}"] = f"""exists (
select 1 from pg_class r join pg_policy p on p.polrelid=r.oid
where r.oid=to_regclass('public.{table}') and r.relkind='r' and r.relrowsecurity
 and not r.relforcerowsecurity and p.polname='{policy}' and p.polcmd='*' and p.polpermissive
 and p.polroles=array[(select oid from pg_roles where rolname='costflow_business')]
 and pg_get_expr(p.polqual,p.polrelid)='(org_id = ''local''::text)'
 and pg_get_expr(p.polwithcheck,p.polrelid)='(org_id = ''local''::text)'
 and (select count(*) from pg_policy where polrelid=r.oid)=1 and {grants}
 and not has_table_privilege('anon',r.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_table_privilege('authenticated',r.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_any_column_privilege('anon',r.oid,'SELECT,INSERT,UPDATE,REFERENCES')
 and not has_any_column_privilege('authenticated',r.oid,'SELECT,INSERT,UPDATE,REFERENCES')
 and not exists(select 1 from aclexplode(r.relacl) a where a.grantee=0)
 and not exists(select 1 from pg_attribute c cross join lateral aclexplode(c.attacl) a
                where c.attrelid=r.oid and a.grantee=0))"""
    columns = {
        "business_flow_leaf_financial_fingerprints": "input_active published_project_id output_hash",
        "business_source_snapshot_manifests": "hash_schema",
        "business_project_rollup_outputs": "storage_schema content_hash_schema",
        "business_project_financial_publications": "input_hash presentation_hash",
        "business_event_delivery_counter": "scope_history_floor",
        "business_change_events": "previous_scope_sequence",
        "business_mutation_event_receipts": "scope_key previous_scope_sequence",
        "business_project_content_heads": "delta_sequence last_operation_id edit_metadata",
        "business_flow_content_heads": "snapshot_metadata snapshot_metadata_hash input_hash edit_context data_input_hash",
        "business_source_fingerprint_rows": "input_binding",
    }
    for table, names in columns.items():
        for name in names.split():
            checks[f"v2.column.{table}.{name}"] = (
                "exists(select 1 from information_schema.columns "
                f"where table_schema='public' and table_name='{table}' and column_name='{name}')"
            )
    indexes = {
        "flow_leaf_financial_source_idx": ("business_flow_leaf_financial_fingerprints", "USING btree (org_id, source_key, record_key)"),
        "project_content_nodes_bucket": ("business_project_content_nodes", "USING btree (org_id, project_id, bucket_id, node_key)"),
        "flow_content_nodes_bucket": ("business_flow_content_nodes", "USING btree (org_id, scope_hash, bucket_id, row_id)"),
        "business_compute_jobs_source_records_gin": ("business_compute_jobs", "USING gin (public.business_source_job_record_tokens(request_scope)) WITH (fastupdate=off) WHERE (job_type = ANY (ARRAY['fingerprint_source_rows'::text, 'rebuild_split_rows'::text, 'rebuild_project_resolution'::text, 'rebuild_vendor_resolution'::text])) AND request_scope ? 'source_records'::text"),
        "business_compute_jobs_legacy_source_scope_idx": ("business_compute_jobs", "USING btree (job_type, job_id) WHERE (job_type = ANY (ARRAY['fingerprint_source_rows'::text, 'rebuild_split_rows'::text, 'rebuild_project_resolution'::text, 'rebuild_vendor_resolution'::text])) AND NOT request_scope ? 'source_records'::text"),
        "business_adjustment_history_reference_idx": ("business_adjustment_history", "USING btree (reference_key)"),
        "business_adjustment_history_row_idx": ("business_adjustment_history", "USING btree ((payload ->> 'row_id'::text)) WHERE (payload ->> 'row_id'::text) IS NOT NULL"),
        "business_adjustment_history_record_idx": ("business_adjustment_history", "USING btree ((payload ->> 'record_id'::text)) WHERE (payload ->> 'record_id'::text) IS NOT NULL"),
        "cloud_vendor_master_contract_name_idx": ("cloud_vendor_master", "USING btree (org_id, lower(btrim(vendor_name)), vendor_id) INCLUDE (vendor_name) WHERE COALESCE(is_deleted, 0) = 0"),
    }
    for name, (table, shape) in indexes.items():
        # PostgreSQL's pretty deparser qualifies only objects outside search_path.
        # Build the expected spelling from the exact relation/function OIDs so
        # both maintenance and normal sessions verify the same index definition.
        arguments = "i.indrelid::regclass"
        if "public.business_source_job_record_tokens" in shape:
            shape = shape.replace("public.business_source_job_record_tokens", "%s")
            arguments += ",to_regproc('public.business_source_job_record_tokens')"
        definition = f"CREATE INDEX {name} ON %s {shape}".replace("'", "''")
        checks[f"v2.index.{name}"] = f"""exists (
select 1 from pg_index i where i.indexrelid=to_regclass('public.{name}')
 and i.indrelid=to_regclass('public.{table}') and i.indisvalid and i.indisready
 and pg_get_indexdef(i.indexrelid,0,true)=format('{definition}',{arguments}))"""
    constraints = {
        ("business_project_runtime_snapshots", "business_project_runtime_snapshots_pkey"):
            "PRIMARY KEY (org_id, project_id, revision, view_key, contract_version, content_hash)",
        ("business_project_runtime_snapshots", "project_runtime_body_present"):
            "CHECK (((payload IS NOT NULL) OR ((payload_gzip IS NOT NULL) AND (octet_length(payload_gzip) > 0))))",
        ("business_flow_content_nodes", "business_flow_content_nodes_row_hash_check"):
            "CHECK (((length(row_hash) = 64) AND (row_hash !~ '[^0-9a-f]'::text)))",
        ("business_project_content_heads", "business_project_content_heads_manifest_check"):
            "CHECK (((jsonb_typeof(manifest) = 'object'::text) AND COALESCE(((manifest ->> 'schema'::text) = ANY (ARRAY['project_bucket_root.v1'::text, 'project_bucket_root.v2'::text])), false)))",
        ("business_flow_content_heads", "flow_snapshot_metadata_binding"):
            "CHECK ((((snapshot_metadata IS NULL) AND (snapshot_metadata_hash IS NULL) AND (input_hash IS NULL)) OR ((snapshot_metadata IS NOT NULL) AND (jsonb_typeof(snapshot_metadata) = 'object'::text) AND (snapshot_metadata_hash IS NOT NULL) AND (snapshot_metadata_hash ~ '^[0-9a-f]{64}$'::text) AND (input_hash IS NOT NULL) AND (input_hash ~ '^[0-9a-f]{64}$'::text))))",
    }
    for (table, name), definition in constraints.items():
        escaped = definition.replace("'", "''")
        checks[f"v2.constraint.{name}"] = f"""exists (
select 1 from pg_constraint c where c.conrelid=to_regclass('public.{table}')
 and c.conname='{name}' and c.convalidated and c.conislocal and c.coninhcount=0
 and pg_get_constraintdef(c.oid,false)='{escaped}')"""
    checks["v2.source_input_version"] = """exists (
select 1 from pg_attribute a join pg_attrdef d on d.adrelid=a.attrelid and d.adnum=a.attnum
where a.attrelid=to_regclass('public.source_transactions') and a.attname='fingerprint_input_version'
 and not a.attisdropped and a.attnotnull and format_type(a.atttypid,a.atttypmod)='uuid'
 and a.attidentity='' and a.attgenerated='' and pg_get_expr(d.adbin,d.adrelid)='gen_random_uuid()')
and exists(select 1 from pg_trigger t join pg_proc p on p.oid=t.tgfoid
 where t.tgrelid=to_regclass('public.source_transactions') and t.tgname='source_fingerprint_input_version'
 and t.tgenabled='O' and t.tgtype=23 and not t.tgisinternal
 and p.oid=to_regprocedure('public.advance_source_fingerprint_input_version()') and not p.prosecdef
 and regexp_replace(p.prosrc,'[[:space:]]','','g')=
 'beginnew.fingerprint_input_version:=gen_random_uuid();returnnew;end;')"""
    for view in ("business_project_financial_snapshot_read", "business_project_financial_current_read"):
        checks[f"v2.view.{view}"] = f"""exists (
select 1 from pg_class r where r.oid=to_regclass('public.{view}') and r.relkind='v'
 and r.reloptions @> array['security_invoker=true']
 and has_table_privilege('costflow_business',r.oid,'SELECT')
 and not has_table_privilege('costflow_business',r.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_table_privilege('anon',r.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_table_privilege('authenticated',r.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
 and not has_any_column_privilege('costflow_business',r.oid,'INSERT,UPDATE,REFERENCES')
 and not has_any_column_privilege('anon',r.oid,'SELECT,INSERT,UPDATE,REFERENCES')
 and not has_any_column_privilege('authenticated',r.oid,'SELECT,INSERT,UPDATE,REFERENCES')
 and not exists(select 1 from aclexplode(r.relacl) a where a.grantee=0))"""
    return checks


_MIGRATION_SCHEMA_TOKENS = {
    # Intermediate V2 shapes are superseded; shipping readback verifies final 086.
    **{f"{number:03d}": set() for number in range(61, 86)},
    "086": set(_v2_schema_checks()),
    "059": set(_candidate_059_schema_checks()),
    "060": set(_leaf_override_schema_checks()),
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
    "045": {"table.business_financial_ledgers", "table.business_financial_ledger_links",
            "table.business_financial_ledger_flags", "table.business_financial_ledger_comparisons"},
    "046": {"table.business_edit_history", "table.business_edit_history_moves"},
    "047": {"table.business_mutation_batches"},
    "048": {"table.business_project_analysis_heads", "table.business_project_analysis_rows"},
    "049": {"table.business_ledger_comparison_generation"},
    "050": {"table.business_event_delivery_counter", "table.business_mutation_event_receipts",
            "business_change_events.delivery_sequence"},
    "051": {"table.business_project_runtime_snapshots"},
    "052": {"business_project_runtime_snapshots.payload_gzip"},
    "053": {"table.business_runtime_query_transfers"},
    "054": {"cloud_vendor_master.scope_cost_codes", "cloud_vendor_master.scope_codes_manual",
            "table.business_supplier_scope_code_cache"},
    "055": {"cloud_vendor_master.is_supplemental", "cloud_vendor_master.recognition_aliases",
            "business_vendor_resolution_rows.recognition_schema_version"},
    "056": {"table.business_retired_worker_master", "table.business_supplier_retirement",
            "table.business_supplier_retirement_links", "table.business_retained_flow_recognition",
            "cloud_vendor_master.retirement_notes", "security.retired_worker_read_only",
            "security.retirement_records_append_only", "schema.worker_master_absent"},
    "057": {"table.business_dependency_revisions", "security.dependency_scope"},
    "058": {"table.business_project_terminal_coverage",
            "business_project_runtime_snapshots.terminal_coverage_hash",
            "security.terminal_coverage", "schema.terminal_coverage_foreign_key"},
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
    if contracts and contracts[0]["version"] in {"045", "059"}:
        if set(schema_lines) != expected_schema_tokens:
            missing = sorted(expected_schema_tokens - set(schema_lines))
            unexpected = sorted(set(schema_lines) - expected_schema_tokens)
            raise RuntimeError(
                "release migration schema or security readback mismatch: "
                f"missing={missing}; unexpected={unexpected}"
            )
        return {
            "ordered_versions": [contract["version"] for contract in contracts],
            "migrations": [{key: item[key] for key in ("version", "filename", "raw_sha256", "ledger_sha256")}
                           for item in contracts],
            "ledger_readback_sha256": _text_sha256(ledger_stdout),
            "schema_identity_sha256": _canonical_sha256(sorted(expected_schema_tokens)),
            "schema_identity_count": len(expected_schema_tokens), "verified": True,
        }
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


def _migration_ledger_readback_sql(contracts: tuple[dict[str, str], ...] | None = None) -> str:
    versions = ",".join(f"'{item['version']}'" for item in (contracts or _migration_contracts()))
    return (
        "select migration_version || '|' || filename || '|' || sha256 "
        "from public.phase9_shadow_migrations "
        f"where migration_version in ({versions}) "
        "order by migration_version"
    )


def _migration_schema_readback_sql(contracts: tuple[dict[str, str], ...] | None = None) -> str:
    if contracts is not None and contracts != _migration_contracts():
        if contracts and contracts[0]["version"] == "059":
            _candidate_059_migration_sql(contracts)
        else:
            _upgrade_migration_sql(contracts)
    if contracts and contracts[0]["version"] == "059":
        _candidate_059_migration_sql(contracts)  # Reject hand-crafted or mixed contracts before readback.
        return "\nunion all\n".join(
            f"select '{token}' where {condition}"
            for token, condition in _candidate_059_schema_checks().items()
        ) + "\norder by 1"
    if contracts and contracts[0]["version"] == "045":
        _upgrade_migration_sql(contracts)  # Reject partial or altered release catalogs.
        tokens = set().union(*(_MIGRATION_SCHEMA_TOKENS[item["version"]] for item in contracts))
        tables = sorted(token.removeprefix("table.") for token in tokens if token.startswith("table."))
        columns = sorted(token for token in tokens if token.split(".")[0] not in {"table", "schema", "security", "seal", "leaf", "v2"})
        table_values = ",".join(f"('{name}')" for name in tables)
        column_values = ",".join(f"('{token.split('.')[0]}','{token.split('.')[1]}')" for token in columns)
        extra_checks = {}
        if any(item["version"] == "086" for item in contracts):
            extra_checks.update(_v2_schema_checks())
        if any(item["version"] == "059" for item in contracts):
            extra_checks.update(_candidate_059_schema_checks())
        if any(item["version"] == "060" for item in contracts):
            extra_checks.update(_leaf_override_schema_checks())
        extra_sql = "".join(
            f"\nunion all select '{token}' where {condition}"
            for token, condition in extra_checks.items()
        )
        return f"""
select 'table.' || name from (values {table_values}) expected(name)
where to_regclass('public.' || name) is not null
union all select expected.table_name || '.' || expected.column_name
from (values {column_values}) expected(table_name,column_name)
join information_schema.columns observed using(table_name,column_name) where observed.table_schema='public'
union all select 'schema.worker_master_absent' where to_regclass('public.cloud_worker_master') is null
union all select 'security.retired_worker_read_only'
where has_table_privilege('costflow_business','public.business_retired_worker_master','SELECT')
  and not has_table_privilege('costflow_business','public.business_retired_worker_master','INSERT,UPDATE,DELETE,TRUNCATE')
union all select 'security.retirement_records_append_only'
where not exists (
  select 1 from (values ('business_supplier_retirement'),('business_supplier_retirement_links'),
                       ('business_retained_flow_recognition')) expected(name)
  left join pg_class relation on relation.oid=to_regclass('public.' || name)
  where relation.oid is null or not relation.relrowsecurity
     or not has_table_privilege('costflow_business',relation.oid,'SELECT')
     or not has_table_privilege('costflow_business',relation.oid,'INSERT')
     or has_table_privilege('costflow_business',relation.oid,'UPDATE,DELETE,TRUNCATE')
     or has_table_privilege('anon',relation.oid,'SELECT,INSERT,UPDATE,DELETE')
     or has_table_privilege('authenticated',relation.oid,'SELECT,INSERT,UPDATE,DELETE')
)
union all select expected.token
from (values ('business_dependency_revisions','costflow_dependency_scope','security.dependency_scope',true),
             ('business_project_terminal_coverage','costflow_project_terminal_coverage','security.terminal_coverage',false))
  expected(name,policy_name,token,mutable)
join pg_class relation on relation.oid=to_regclass('public.' || expected.name)
join pg_policies policy on policy.schemaname='public' and policy.tablename=expected.name
  and policy.policyname=expected.policy_name
where relation.relrowsecurity and policy.roles=array['costflow_business']::name[]
  and (select count(*) from pg_policies all_policies
       where all_policies.schemaname='public' and all_policies.tablename=expected.name)=1
  and policy.cmd='ALL' and policy.qual='(org_id = ''local''::text)'
  and policy.with_check='(org_id = ''local''::text)'
  and has_table_privilege('costflow_business',relation.oid,'SELECT')
  and has_table_privilege('costflow_business',relation.oid,'INSERT')
  and has_table_privilege('costflow_business',relation.oid,'UPDATE')=expected.mutable
  and has_table_privilege('costflow_business',relation.oid,'DELETE')=expected.mutable
  and not has_table_privilege('costflow_business',relation.oid,'TRUNCATE')
  and not has_table_privilege('anon',relation.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
  and not has_table_privilege('authenticated',relation.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
union all select 'schema.terminal_coverage_foreign_key'
from pg_constraint constraint_row
where constraint_row.conrelid='public.business_project_runtime_snapshots'::regclass
  and constraint_row.confrelid='public.business_project_terminal_coverage'::regclass
  and constraint_row.contype='f' and constraint_row.convalidated
  and constraint_row.conkey=array[
    (select attnum from pg_attribute where attrelid=constraint_row.conrelid and attname='org_id'),
    (select attnum from pg_attribute where attrelid=constraint_row.conrelid and attname='terminal_coverage_hash')]
  and constraint_row.confkey=array[
    (select attnum from pg_attribute where attrelid=constraint_row.confrelid and attname='org_id'),
    (select attnum from pg_attribute where attrelid=constraint_row.confrelid and attname='content_hash')]
{extra_sql}
order by 1
"""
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


def _parse_prebuilt_compose_services(stdout: str, *, expected_image_id: str) -> set[str]:
    """Reject inherited build/pull behavior before stopping a running service."""
    try:
        config = json.loads(stdout)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("prebuilt compose config readback is invalid") from exc
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict):
        raise RuntimeError("prebuilt compose config services are missing")
    for name in _MANAGED_PRODUCTION_SERVICES:
        service = services.get(name)
        if not isinstance(service, dict) or (
            service.get("image") != expected_image_id
            or service.get("build") is not None
            or service.get("pull_policy") != "never"
        ):
            raise RuntimeError(f"prebuilt compose image/build/pull policy is invalid: {name}")
    return set(services)


_UPGRADE_DATABASE_CLIENTS = (
    "supabase-kong", "costflow-business-api", "costflow-projection-job-executor",
    "costflow-diagnostics-retention", "costflow-admin", "ai-gateway",
    "supabase-auth", "supabase-rest", "supabase-pooler",
)
_UPGRADE_BUSINESS_CONTAINERS = frozenset(_UPGRADE_DATABASE_CLIENTS[1:4])


def _database_sql_command(statement: str, *, database: str = "template1") -> str:
    if database not in {"postgres", "template1"}:
        raise ValueError("unsupported database control connection")
    encoded = base64.b64encode(statement.encode()).decode("ascii")
    return (f"printf %s {shlex.quote(encoded)} | base64 -d | "
            + _docker_cmd("exec -i supabase-db psql -X -qAt -v ON_ERROR_STOP=1 -U supabase_admin -d " + database))


def _database_clients_capture_command(*, allow_absent_business: bool = False) -> str:
    template = '{"id":"{{.Id}}","name":"{{.Name}}","image":"{{.Image}}","running":{{.State.Running}}}'
    if allow_absent_business:
        commands = ["set -eu"]
        for name in _UPGRADE_DATABASE_CLIENTS:
            inspect = _docker_cmd("inspect --format " + shlex.quote(template) + " " + name)
            if name in _UPGRADE_BUSINESS_CONTAINERS:
                present = _docker_cmd("ps -a --filter " + shlex.quote(f"name=^/{name}$") + " --format '{{.ID}}'")
                commands.append(f'ids=$( {present} ); if test -n "$ids"; then {inspect}; fi')
            else:
                commands.append(inspect)
        return "; ".join(commands)
    return _docker_cmd("inspect --format " + shlex.quote(template) + " " + " ".join(_UPGRADE_DATABASE_CLIENTS))


def _parse_database_clients(stdout: str, *, require_running: bool = True,
                            allow_absent_business: bool = False) -> list[dict[str, Any]]:
    try:
        clients = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    except ValueError as exc:
        raise ValueError("database client inventory is invalid") from exc
    if not (6 <= len(clients) <= 9 if allow_absent_business else len(clients) == 9):
        raise ValueError("database client inventory is incomplete")
    for client in clients:
        if not isinstance(client, dict) or set(client) != {"id", "name", "image", "running"}:
            raise ValueError("database client descriptor is invalid")
        if (not re.fullmatch(r"[0-9a-f]{64}", str(client["id"])) or type(client["running"]) is not bool
                or (require_running and client["running"] is not True)):
            raise ValueError("database client must have a running immutable container identity")
        _clean_image_id(client["image"], field="database client image")
        if client["name"] not in {"/" + name for name in _UPGRADE_DATABASE_CLIENTS}:
            raise ValueError("unexpected database client name")
    by_name = {client["name"].removeprefix("/"): client for client in clients}
    if len(by_name) != len(clients) or len({client["id"] for client in clients}) != len(clients):
        raise ValueError("database client identity is duplicated")
    required = set(_UPGRADE_DATABASE_CLIENTS) - (_UPGRADE_BUSINESS_CONTAINERS if allow_absent_business else set())
    if not required <= set(by_name):
        raise ValueError("required database client is missing")
    return [by_name[name] for name in _UPGRADE_DATABASE_CLIENTS if name in by_name]


def _database_clients_action_command(clients: list[dict[str, Any]], action: str) -> str:
    if action not in {"start", "stop"} or not clients:
        raise ValueError("database client action is invalid")
    # Recheck ID, name and image immediately before every exact-container action.
    commands = ["set -eu"]
    for client in clients:
        identity = client["id"]
        if not re.fullmatch(r"[0-9a-f]{64}", str(identity)):
            raise ValueError("database client action identity is invalid")
        # An unprivileged Docker inspect can emit a blank stdout line before
        # failing. The sudo fallback then appends the real result. Discard only
        # empty lines; keep every identity field and every nonempty result exact.
        observed = _docker_cmd("inspect --format '{{.Id}}|{{.Name}}|{{.Image}}' " + identity) + " | sed '/^$/d'"
        expected = "|".join(str(client[key]) for key in ("id", "name", "image"))
        commands.append(f'test "$( {observed} )" = {shlex.quote(expected)}')
    ids = " ".join(client["id"] for client in clients)
    commands.append(_docker_cmd(f"{action} " + ("--time 60 " if action == "stop" else "") + ids) + " >/dev/null")
    states = _docker_cmd("inspect --format '{{.State.Running}}' " + ids) + " | sed '/^$/d'"
    expected_state = "false" if action == "stop" else "true"
    commands.append(f'test "$( {states} | sort -u )" = {expected_state}')
    return "; ".join(commands)


def _reopen_upgrade_database_sql(identity: Mapping[str, Any]) -> str:
    source = _parse_database_recovery_identity(json.dumps(dict(identity)))
    if source["database"] != "postgres":
        raise ValueError("only the verified live database can be reopened")
    return f"""do $reopen$ begin
 if not exists(select 1 from ({_database_metadata_rows_sql()}) d
   where datname='postgres' and oid={source['oid']} and datdba={source['owner_oid']}
     and metadata_sha256='{source['metadata_sha256']}') then
  raise exception 'live database identity changed before reopening';
 end if;
 alter database postgres allow_connections true;
end $reopen$;
"""


def _prepare_upgrade_database(plan: dict[str, Any], run_remote: Callable[..., str]) -> dict[str, Any]:
    clients = _parse_database_clients(run_remote("database:capture-clients", _database_clients_capture_command(), timeout=60))
    recovery: dict[str, Any] = {"run_token": hashlib.sha256(str(plan["recovery_run_id"]).encode()).hexdigest()[:20],
                                "clients": clients, "public_entry_reopened": False, "stage": "captured"}
    plan["database_recovery"] = recovery
    run_remote("database:stop-clients", _database_clients_action_command(clients, "stop"), timeout=300)
    recovery["stage"] = "clients_stopped"
    source = _parse_database_recovery_identity(run_remote(
        "database:capture-source", _database_sql_command(_database_recovery_capture_sql()), timeout=60))
    recovery["source_identity"] = source
    # A restored pending HTTP request must not repeat an external action that
    # the live worker completed while the candidate was being validated.
    side_effects = """do $effects$ declare pending boolean; begin
 if to_regclass('net.http_request_queue') is not null then
  execute 'select exists(select 1 from net.http_request_queue)' into pending;
  if pending then raise exception 'pending external HTTP work blocks database maintenance'; end if;
 end if;
 if to_regclass('cron.job') is not null then
  execute 'select exists(select 1 from cron.job where active)' into pending;
  if pending then raise exception 'active scheduled work blocks database maintenance'; end if;
 end if;
end $effects$;"""
    run_remote("database:external-work-idle", _database_sql_command(side_effects, database="postgres"), timeout=60)
    clone = _parse_database_recovery_identity(run_remote("database:create-rollback-clone", _database_sql_command(
        _database_clone_sql(run_token=recovery["run_token"], source_identity=source)), timeout=300))
    if clone["metadata_sha256"] != source["metadata_sha256"] or clone["datallowconn"] or clone["oid"] == source["oid"]:
        raise RuntimeError("database clone did not preserve the protected pre-upgrade identity")
    recovery.update(clone_identity=clone, stage="clone_verified")
    return recovery


def _business_ready_command(compose: str, version: str) -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("readiness version is invalid")
    program = """import json,time,urllib.request
import costflow
for attempt in range(60):
 try:
  with urllib.request.urlopen('http://127.0.0.1:8080/ready',timeout=3) as response:
   ready=json.load(response)
  with urllib.request.urlopen('http://127.0.0.1:8080/meta/version',timeout=3) as response:
   metadata=json.load(response)
  assert ready['ok'] is True and ready['configured'] is True
  assert metadata['api_version']==ready['api_version']
  assert costflow.__version__==VERSION
  print('business-ready'); break
 except Exception:
  if attempt==59: raise SystemExit('business readiness failed') from None
  time.sleep(1)
""".replace("VERSION", repr(version))
    return _docker_cmd(f"{compose} exec -T business_api python -c " + shlex.quote(program))


def _upgrade_oneoff_options(run_token: str, purpose: str) -> tuple[str, str]:
    _database_recovery_names(run_token)
    if purpose not in {"retire", "vendor"}:
        raise ValueError("unsupported upgrade process")
    name = f"costflow-230-{purpose}-{run_token}"
    return name, f"--rm --no-deps -T --name {name} --label com.costflow.recovery-token={run_token}"


def _upgrade_oneoff_absent_command(name: str) -> str:
    if not re.fullmatch(r"costflow-230-(retire|vendor)-[a-z0-9]{12,24}", name):
        raise ValueError("unsupported upgrade process name")
    inventory = _docker_cmd("ps -a --filter " + shlex.quote(f"name=^/{name}$") + " --format '{{.ID}}'")
    return f'ids=$( {inventory} ); test -z "$ids"'


def _stop_upgrade_oneoffs_command(run_token: str, image_id: str) -> str:
    expected_image = _clean_image_id(image_id, field="upgrade process image")
    commands = ["set -eu"]
    for purpose in ("retire", "vendor"):
        name, _options = _upgrade_oneoff_options(run_token, purpose)
        inventory = _docker_cmd("ps -a --filter " + shlex.quote(f"name=^/{name}$") + " --format '{{.ID}}'")
        full_id = _docker_cmd("inspect --format '{{.Id}}' " + name)
        identity = _docker_cmd("inspect --format " + shlex.quote('{{.Name}}|{{.Image}}|{{index .Config.Labels "com.costflow.recovery-token"}}') + ' "$container_id"')
        expected = shlex.quote(f"/{name}|{expected_image}|{run_token}")
        old_id_inventory = _docker_cmd('ps -a --filter "id=$container_id" --format \'{{.ID}}\'')
        gone = f'by_name=$( {inventory} ); test -z "$by_name"; by_id=$( {old_id_inventory} ); test -z "$by_id"'
        stop = _docker_cmd('stop --time 60 "$container_id"')
        # --rm may remove a completed process between inventory and inspection
        # or stop. Only a successful second read proving both identities absent
        # can turn that specific race into an already-finished result.
        commands.append(
            f'ids=$( {inventory} ); if test -n "$ids"; then '
            f'if container_id=$( {full_id} ); then '
            f'if observed=$( {identity} ); then test "$observed" = {expected}; '
            f'if ! {stop} >/dev/null; then {gone}; fi; '
            f'else {gone}; fi; '
            f'else container_id="$ids"; {gone}; fi; fi'
        )
    return "; ".join(commands)


def _retire_workers_command(compose: str, run_token: str) -> str:
    program = """import asyncio,json,os,psycopg
from psycopg.rows import dict_row
from business_api.supplier_retirement import ensure_supplier_retirement
async def migrate():
 async with await psycopg.AsyncConnection.connect(os.environ['BUSINESS_DB_DSN'],row_factory=dict_row) as connection:
  async with connection.cursor() as cursor:
   await ensure_supplier_retirement(cursor)
 print('supplier-retirement-ready')
asyncio.run(migrate())
"""
    name, options = _upgrade_oneoff_options(run_token, "retire")
    return ("set -eu; " + _upgrade_oneoff_absent_command(name) + "; "
            + _docker_cmd(f"{compose} run {options} business_api python -c " + shlex.quote(program)))


def _restore_upgrade_maintenance(values: dict[str, str], plan: dict[str, Any],
                                 rollback: dict[str, Any]) -> dict[str, Any]:
    recovery = plan.get("database_recovery")
    if not recovery or recovery.get("public_entry_reopened") is not False:
        raise RuntimeError("automatic database recovery is unavailable after public entry may have reopened")

    def remote(stage: str, command: str, timeout: int = 300) -> str:
        result = _ssh(values, command, timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"maintenance recovery {stage} failed; stderr_sha256={_text_sha256(result.stderr or '')}")
        return result.stdout or ""

    remote("stop-upgrade-processes", _stop_upgrade_oneoffs_command(recovery["run_token"], plan["recovery_candidate_image"]))
    current_clients = _parse_database_clients(remote("clients", _database_clients_capture_command(
        allow_absent_business=True)), require_running=False, allow_absent_business=True)
    previous = {item["name"]: item for item in recovery["clients"]}
    for item in current_clients:
        if item["name"].removeprefix("/") in _UPGRADE_BUSINESS_CONTAINERS:
            if item["image"] not in {plan["recovery_current_image"], plan["recovery_candidate_image"]}:
                raise RuntimeError("unapproved business image appeared during maintenance recovery")
        elif any(item[key] != previous[item["name"]][key] for key in ("id", "image")):
            raise RuntimeError("database client identity changed during maintenance recovery")
    remote("stop-clients", _database_clients_action_command(current_clients, "stop"))
    source = recovery.get("source_identity")
    if recovery.get("clone_identity"):
        current = _parse_database_recovery_identity(remote("source", _database_sql_command(_database_recovery_capture_sql())))
        restored = _parse_database_recovery_identity(remote("cutback", _database_sql_command(_database_cutback_sql(
            run_token=recovery["run_token"], source_identity=source, clone_identity=recovery["clone_identity"],
            current_source_identity=current, public_entry_reopened=False))))
        if restored["oid"] != recovery["clone_identity"]["oid"] or restored["metadata_sha256"] != source["metadata_sha256"]:
            raise RuntimeError("restored database identity differs from the pre-upgrade clone")
        recovery["restored_identity"] = restored
    elif source:
        # Clone construction can fail after fencing but before any migration.
        # Reopen only the unchanged original OID and metadata, never an unverified clone.
        remote("reopen-original", _database_sql_command(_reopen_upgrade_database_sql(source)))
    remote("configuration", rollback["commands"]["restore_remote_shell"])
    remote("old-business", rollback["commands"]["restart_remote_shell"])
    if remote("old-readiness", rollback["commands"]["old_database_ready"]).strip() != "business-ready":
        raise RuntimeError("old service did not reach database readiness after recovery")
    internal = [item for item in recovery["clients"]
                if item["name"].removeprefix("/") not in _UPGRADE_BUSINESS_CONTAINERS | {"supabase-kong"}]
    remote("internal-clients", _database_clients_action_command(internal, "start"))
    recovery["public_entry_reopened"] = True
    remote("public-entry", _database_clients_action_command(
        [item for item in recovery["clients"] if item["name"] == "/supabase-kong"], "start"))
    recovery["stage"] = "previous_release_restored"
    return dict(recovery)


def _deploy_restart_readback(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    release_source_binding: dict[str, Any],
    expected_business_image_id: str,
    release_version: str = "2.2.2",
    candidate_migration_profile: str | None = None,
    on_database_prepared: Callable[[], None] | None = None,
) -> tuple[list[StepResult], dict[str, Any]]:
    _validate_publication_mode_migrations(values, release_version, candidate_migration_profile=candidate_migration_profile)
    server_dir = str(plan["server_dir"]).rstrip("/")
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

    compose_command = _compose_command(plan)
    remote_prefix = f"cd {shlex.quote(server_dir)} && "
    successor_release = release_version == release_226_tail.RELEASE_VERSION
    config_options = "--format json" if successor_release else "--services"
    services_stdout = run_remote(
        "verify:compose",
        f"{remote_prefix}{_docker_cmd(f'{compose_command} config {config_options}')}",
        timeout=120,
    )
    configured_services = (
        _parse_prebuilt_compose_services(
            services_stdout, expected_image_id=expected_business_image_id
        )
        if successor_release
        else {line.strip() for line in services_stdout.splitlines() if line.strip()}
    )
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

    migration_contracts = _migration_contracts(release_version, candidate_migration_profile=candidate_migration_profile)
    if successor_release:
        if on_database_prepared is None:
            raise RuntimeError("database recovery evidence callback is required before maintenance")
        recovery = _prepare_upgrade_database(plan, run_remote)
        on_database_prepared()
        run_remote("database:reopen-for-upgrade", _database_sql_command(
            _reopen_upgrade_database_sql(recovery["source_identity"])), timeout=60)
        recovery["stage"] = "upgrading"
    migration_stage = "migration:apply-045-086" if successor_release else "migration:apply-042-044"
    if candidate_migration_profile is not None:
        migration_stage = "migration:apply-candidate-059"
    run_remote(
        migration_stage,
        _migration_apply_command(migration_contracts),
        timeout=600,
    )
    ledger_stdout = run_remote(
        "migration:ledger-readback",
        _docker_cmd(
            "exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
            "-U postgres -d postgres -c " + shlex.quote(_migration_ledger_readback_sql(migration_contracts))
        ),
        timeout=60,
    )
    schema_stdout = run_remote(
        "migration:schema-readback",
        _docker_cmd(
            "exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
            "-U postgres -d postgres -c " + shlex.quote(_migration_schema_readback_sql(migration_contracts))
        ),
        timeout=60,
    )
    migration_readback = _parse_migration_readback(
        ledger_stdout=ledger_stdout,
        schema_stdout=schema_stdout,
        contracts=migration_contracts,
    )

    if successor_release:
        retirement = run_remote("upgrade:supplier-retirement", remote_prefix + _retire_workers_command(
            compose_command, plan["database_recovery"]["run_token"]), timeout=300)
        if retirement.strip() != "supplier-retirement-ready":
            raise RuntimeError("supplier retirement did not reach its committed terminal")

    if not successor_release:
        run_remote(
            "deploy:quiesce-business-api",
            f"{remote_prefix}{_docker_cmd(f'{compose_command} stop business_api')}",
            timeout=300,
        )
    # Compose 2.27 run has neither --no-build nor --pull. The successor's
    # merged config was verified above to remove build and require pull=never.
    oneoff_absent = ""
    if successor_release:
        oneoff_name, run_options = _upgrade_oneoff_options(plan["database_recovery"]["run_token"], "vendor")
        oneoff_absent = "set -eu; " + _upgrade_oneoff_absent_command(oneoff_name) + "; "
    else:
        run_options = "--rm --no-deps --no-build --pull never"
    upgrade_compose_command = (
        f"{compose_command} run {run_options} business_api "
        "python -m business_api.vendor_match_key_upgrade"
    )
    upgrade_command = f"{remote_prefix}{oneoff_absent}{_docker_cmd(upgrade_compose_command)}"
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
            + ("" if successor_release else f" && {_docker_cmd(f'{compose_command} restart kong')}")
        ),
        timeout=600,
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
        inspect_stdout, expected_image_id=expected_business_image_id,
        expected_publication_mode=_requested_publication_mode(values),
        expected_scalar_edit_mode=_requested_scalar_edit_mode(values),
        expected_source_flow_deltas=_requested_source_flow_deltas(values),
    )
    # A second `compose run` inherits the service's static IP and conflicts
    # with the running API. Verify the new containers first, then execute the
    # unchanged full validator inside the verified API container.
    post_restart_upgrade = _parse_vendor_match_key_upgrade(
        run_remote(
            "readback:vendor-match-keys",
            remote_prefix + _docker_cmd(
                f"{compose_command} exec -T business_api "
                "python -m business_api.vendor_match_key_upgrade"
            ),
            timeout=600,
        )
    )
    if successor_release:
        ready = run_remote("readback:database-ready", remote_prefix + _business_ready_command(
            compose_command, release_version), timeout=300).strip()
        if ready != "business-ready":
            raise RuntimeError("candidate database readiness did not reach its terminal")
        recovery = plan["database_recovery"]
        internal_clients = [item for item in recovery["clients"]
                            if item["name"].removeprefix("/") not in _UPGRADE_BUSINESS_CONTAINERS | {"supabase-kong"}]
        run_remote("database:restart-internal-clients", _database_clients_action_command(internal_clients, "start"), timeout=120)
        # Treat an uncertain start result as potentially open. A stale clone must
        # never overwrite user writes after the public entry may have reopened.
        recovery["public_entry_reopened"] = True
        recovery["stage"] = "opening_public_entry"
        kong = [item for item in recovery["clients"] if item["name"] == "/supabase-kong"]
        run_remote("database:reopen-public-entry", _database_clients_action_command(kong, "start"), timeout=120)
        recovery["stage"] = "public_entry_open"
    trusted_proxy_post_terminal = run_remote(
        "readback:trusted-proxy-topology",
        remote_prefix + _trusted_proxy_topology_command(compose_command),
        timeout=120,
    ).strip()
    if trusted_proxy_post_terminal != "trusted-proxy-ready":
        raise RuntimeError("trusted proxy topology postcheck did not reach ready")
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
                migration_stage,
                "pass",
                ("fixed candidate migration 059 verified in one hash-bound transaction"
                 if candidate_migration_profile else
                 "missing migrations 061 through 086 applied after verified 060 in one hash-bound transaction"
                 if successor_release else "migrations 042 through 044 applied in one hash-bound transaction"),
            ),
            _step(
                "migration:readback",
                "pass",
                "ordered migration ledger and schema/security identity match the selected release",
            ),
            _step(
                "deploy:quiesce-business-writers" if successor_release else "deploy:quiesce-business-api",
                "pass",
                "all business writers stopped before schema upgrade" if successor_release else "legacy writer stopped before match-key upgrade",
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
    public_8443_reopen_evidence: Path | None = None,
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
    release_version: str = "2.2.2",
    expected_business_current_image_id: str = "",
    provider_firewall_snapshot: Path | None = None,
    expected_provider_firewall_snapshot_sha256: str = "",
    candidate_migration_profile: str | None = None,
    expected_previous_release_version: str = "",
    signed_build_manifest_path: Path | None = None,
    generated_at: datetime | None = None,
) -> tuple[list[StepResult], dict[str, Any], dict[str, Any]]:
    # Keep the historical shipping migration contract unchanged. Rendering a
    # requested mode is not authority to apply an unqualified schema upgrade.
    if candidate_migration_profile is not None:
        if signed_build_manifest_path is None or expected_previous_release_version not in CANDIDATE_059_PREVIOUS_VERSIONS:
            raise ValueError("candidate profile requires signed-build manifest and expected previous version 2.3.3 or 2.3.4")
        signed = _load_product_recovery_signed_build(signed_build_manifest_path)
        if signed["binding"] != release_source_binding:
            raise ValueError("candidate source binding does not match the signed build")
    elif expected_previous_release_version or signed_build_manifest_path is not None:
        raise ValueError("candidate previous-version inputs require an explicit migration profile")
    _validate_publication_mode_migrations(values, release_version, candidate_migration_profile=candidate_migration_profile)
    results: list[StepResult] = []
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    kong_path = str(plan["kong_path"])
    created_at = generated_at or datetime.now(UTC)
    if created_at.tzinfo is None:
        raise ValueError("generated_at must include a timezone")
    created_at = created_at.astimezone(UTC)
    run_id, operator, _, rollback_path, reopen = _validate_apply_rollback_inputs(
        cutover_run_id=cutover_run_id,
        operator_identity=operator_identity,
        public_8443_reopen_evidence=public_8443_reopen_evidence,
        rollback_evidence_out=rollback_evidence_out,
        release_version=release_version,
        provider_firewall_snapshot=provider_firewall_snapshot,
        expected_provider_firewall_snapshot_sha256=expected_provider_firewall_snapshot_sha256,
        expected_public_ip=str(values.get("PHASE9_SSH_HOST") or "").strip(),
        now=created_at,
    )
    production_backup = _load_production_prewrite_backup(
        production_backup_evidence,
        expected_binding=release_source_binding,
        expected_release_version=release_version,
    )
    if release_version == release_226_tail.RELEASE_VERSION:
        firewall_backup = production_backup["backups"]["provider_firewall"]
        backup_path = Path(firewall_backup["reference"]).resolve()
        if (
            str(backup_path) != reopen["path"]
            or firewall_backup["sha256"] != reopen["sha256"]
            or firewall_backup["bytes"] != reopen["bytes"]
            or not backup_path.is_file()
            or _sha256_file(backup_path) != reopen["sha256"]
            or backup_path.stat().st_size != reopen["bytes"]
        ):
            raise ValueError("provider firewall snapshot does not match the prewrite backup descriptor")
    business_image_id = _clean_image_id(expected_business_image_id, field="expected business image")
    rollback_image_id = _clean_image_id(
        expected_business_rollback_image_id,
        field="expected business rollback image",
    )
    current_image_id = business_image_id
    if release_version == release_226_tail.RELEASE_VERSION:
        current_image_id = _clean_image_id(
            _required_apply_value(
                expected_business_current_image_id,
                option="--expected-business-current-image-id",
            ),
            field="expected current business image",
        )
    storage_gate = load_production_deploy_gate(
        production_deploy_gate,
        expected_sha256=expected_production_deploy_gate_sha256,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        required_service_images=dict.fromkeys(_MANAGED_PRODUCTION_SERVICES, current_image_id),
        required_rollback_service_images=dict.fromkeys(
            _MANAGED_PRODUCTION_SERVICES, rollback_image_id
        ),
        expected_backup_target_sha256=expected_backup_target_sha256,
        **(
            {"expected_candidate_image_ids": {business_image_id}}
            if release_version == release_226_tail.RELEASE_VERSION
            else {}
        ),
        now=created_at,
    )
    results.append(
        _step(
            "verify:production-deploy-gate",
            "pass",
            "disk, backup freshness and exact current/rollback images are ready",
        )
    )
    current_services: dict[str, dict[str, Any]] | None = None
    if release_version == release_226_tail.RELEASE_VERSION:
        current_services = _verify_running_business_services(
            values, plan, expected_image_id=current_image_id
        )
        plan["compose_chain"] = _capture_compose_chain(values, plan, current_services)
        if candidate_migration_profile is not None:
            plan["previous_release_identity"] = _verify_candidate_previous_release(
                values, plan, expected_version=expected_previous_release_version,
                expected_image_id=current_image_id, services=current_services,
            )
        results.append(
            _step(
                "verify:current-business-services",
                "pass",
                "all managed running services match the approved pre-deploy current image",
            )
        )
    business_image = _verify_prebuilt_business_image(
        values,
        image_reference=_immutable_business_image_reference(values),
        expected_image_id=business_image_id,
        **(
            {"release_source_binding": release_source_binding}
            if release_version == release_226_tail.RELEASE_VERSION
            else {}
        ),
        **({"candidate_migration_profile": candidate_migration_profile} if candidate_migration_profile else {}),
    )
    if release_version == release_226_tail.RELEASE_VERSION:
        _verify_compose_chain(values, plan["compose_chain"])
    results.append(
        _step(
            "verify:prebuilt-business-image",
            "pass",
            (
                "immutable candidate image and its source labels match the approved release"
                if release_version == release_226_tail.RELEASE_VERSION
                else "immutable image reference resolves to the approved current image"
            ),
        )
    )
    preserved = _preserve_remote_rollback_bundle(
        values,
        plan,
        generated_at=created_at,
    )
    if release_version == release_226_tail.RELEASE_VERSION:
        configuration = []
        for name in ("env", "compose", "kong"):
            descriptor = _read_compose_descriptor(values, preserved[f"{name}_backup"])
            configuration.append(dict(descriptor, path=str(plan[f"{name}_path"]),
                                      backup_path=preserved[f"{name}_backup"]))
        for item in preserved.get("compose_chain", [])[1:]:
            configuration.append(dict(item))
        preserved["configuration"] = configuration
        plan.update(recovery_run_id=run_id, recovery_current_image=current_image_id,
                    recovery_candidate_image=business_image_id)
    rollback = _rollback_payload(
        plan=plan,
        cutover_run_id=run_id,
        operator_identity=operator,
        reopen=reopen,
        preserved=preserved,
        rollback_business_image_id=(
            current_image_id if release_version == release_226_tail.RELEASE_VERSION else rollback_image_id
        ),
        release_version=release_version,
        candidate_migration_profile=candidate_migration_profile,
        generated_at=created_at,
    )
    if release_version != release_226_tail.RELEASE_VERSION:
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

    def patch_configuration() -> None:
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

        if release_version == release_226_tail.RELEASE_VERSION:
            override_text = _candidate_compose_override(
                business_image_id, release_source_binding, values=values,
            )
            override_path = f"{preserved['root']}/candidate.override.yml"
            absent = _ssh(values, f"test ! -e {shlex.quote(override_path)}", timeout=60)
            if absent.returncode != 0:
                raise RuntimeError("candidate compose override already exists")
            _upload_text(values, override_text, override_path)
            override_descriptor = _read_compose_descriptor(values, override_path)
            if (
                override_descriptor["sha256"] != _text_sha256(override_text)
                or override_descriptor["bytes"] != len(override_text.encode("utf-8"))
            ):
                raise RuntimeError("candidate compose override readback does not match exact bytes")
            plan["compose_chain"] = [*plan["compose_chain"], override_descriptor]
            plan["compose_changed"] = False
            plan["compose_diff"] = ""
            results.append(_step("append:candidate-compose", "pass", "hash-bound candidate override appended to the complete live config chain"))
        elif plan["compose_changed"]:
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

    def database_prepared() -> None:
        nonlocal rollback
        rollback = _rollback_payload(plan=plan, cutover_run_id=run_id, operator_identity=operator,
                                     reopen=reopen, preserved=preserved, rollback_business_image_id=current_image_id,
                                     release_version=release_version, generated_at=created_at,
                                     candidate_migration_profile=candidate_migration_profile)
        if not rollback["ready"]:
            raise RuntimeError("pre-upgrade database recovery checkpoint is incomplete")
        _write_immutable_json(rollback_path, rollback)

    try:
        patch_configuration()
        deploy_steps, deployment_readback = _deploy_restart_readback(
            values,
            plan,
            release_source_binding=release_source_binding,
            expected_business_image_id=business_image_id,
            release_version=release_version,
            **({"candidate_migration_profile": candidate_migration_profile} if candidate_migration_profile else {}),
            **({"on_database_prepared": database_prepared} if release_version == release_226_tail.RELEASE_VERSION else {}),
        )
    except Exception as deploy_error:
        recovery = plan.get("database_recovery")
        if recovery:
            result: dict[str, Any] = {"ready": False, "deploy_error_type": type(deploy_error).__name__,
                                      "recovery": dict(recovery)}
            if recovery["public_entry_reopened"] is False:
                try:
                    result["recovery"] = _restore_upgrade_maintenance(values, plan, rollback)
                    result["ready"] = True
                except Exception as restore_error:
                    result["restore_error_type"] = type(restore_error).__name__
                    result["restore_error_sha256"] = _text_sha256(str(restore_error))
            _write_immutable_json(rollback_path.with_name(rollback_path.stem + ".result.json"), result)
            if result["ready"]:
                raise RuntimeError("deployment failed; the pre-upgrade database and previous services were restored") from deploy_error
            raise RuntimeError("deployment failed; automatic restore was not completed; preserve both databases and inspect recovery evidence") from deploy_error
        if release_version == release_226_tail.RELEASE_VERSION:
            restored = _ssh(values, rollback["commands"]["restore_remote_shell"], timeout=120)
            result = {"ready": restored.returncode == 0, "database_touched": False,
                      "deploy_error_type": type(deploy_error).__name__,
                      "configuration_restore_stderr_sha256": _text_sha256(restored.stderr or "")}
            _write_immutable_json(rollback_path.with_name(rollback_path.stem + ".result.json"), result)
            if not result["ready"]:
                raise RuntimeError("deployment configuration failed and its restoration is incomplete") from deploy_error
        raise
    if plan.get("database_recovery"):
        deployment_readback["database_recovery"] = dict(plan["database_recovery"])
    deployment_readback["business_image"] = business_image
    if current_services is not None:
        deployment_readback["prior_services"] = current_services
        deployment_readback["compose_chain"] = list(plan["compose_chain"])
    deployment_readback["production_deploy_gate"] = storage_gate
    deployment_readback["production_prewrite_backup"] = production_backup
    results.extend(deploy_steps)
    return results, rollback, deployment_readback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--release-version",
        choices=("2.2.2", release_226_tail.RELEASE_VERSION),
        default="2.2.2",
    )
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--target", choices=("staging", "prod"), default="prod")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--cutover-run-id", default="")
    parser.add_argument("--operator-identity", default="")
    parser.add_argument("--public-8443-reopen-evidence", type=Path, default=None)
    parser.add_argument("--provider-firewall-snapshot", type=Path, default=None)
    parser.add_argument("--expected-provider-firewall-snapshot-sha256", default="")
    parser.add_argument("--production-backup-evidence", type=Path, default=None)
    parser.add_argument("--production-deploy-gate", type=Path, default=None)
    parser.add_argument("--expected-production-deploy-gate-sha256", default="")
    parser.add_argument("--expected-backup-target-sha256", default="")
    parser.add_argument("--expected-current-image-id", action="append", default=[])
    parser.add_argument("--expected-rollback-image-id", action="append", default=[])
    parser.add_argument("--expected-business-image-id", default="")
    parser.add_argument(
        "--business-image",
        default=None,
        help="Immutable candidate image reference; overrides the env-file value in memory only",
    )
    parser.add_argument("--expected-business-current-image-id", default="")
    parser.add_argument("--expected-business-rollback-image-id", default="")
    parser.add_argument("--rollback-evidence-out", type=Path, default=None)
    parser.add_argument("--expected-commit", default="")
    parser.add_argument("--expected-tree", default="")
    parser.add_argument("--source-archive", type=Path, default=None)
    parser.add_argument("--expected-source-archive-sha256", default="")
    parser.add_argument("--business-scenario", type=Path, default=None)
    parser.add_argument("--signed-build-manifest", type=Path, default=None)
    parser.add_argument("--candidate-migration-profile", choices=(CANDIDATE_059_PROFILE,), default=None)
    parser.add_argument("--expected-previous-release-version", default="")
    parser.add_argument("--promote-min-client-floor", action="store_true")
    parser.add_argument("--prepared-manifest", type=Path, default=None)
    parser.add_argument("--feed-promotion-readback", type=Path, default=None)
    parser.add_argument("--post-promotion-canary", type=Path, default=None)
    parser.add_argument(
        "--business-api-base-url",
        default="https://api.costflowx.com/business-api",
    )
    parser.add_argument("--i-understand-min-client-floor", action="store_true")
    args = parser.parse_args(argv)
    _validate_candidate_profile(args.candidate_migration_profile, args.release_version)
    if args.candidate_migration_profile is not None:
        if args.promote_min_client_floor:
            raise SystemExit("candidate migration profile cannot promote the client version floor")
        if args.expected_previous_release_version not in CANDIDATE_059_PREVIOUS_VERSIONS:
            raise SystemExit("candidate profile requires --expected-previous-release-version 2.3.3 or 2.3.4")
        if args.apply and args.signed_build_manifest is None:
            raise SystemExit("candidate profile requires --signed-build-manifest")
    elif args.expected_previous_release_version:
        raise SystemExit("--expected-previous-release-version requires an explicit candidate migration profile")

    values = _parse_env(args.path)
    if args.business_image is not None:
        values = {**values, "PHASE9_COSTFLOW_BUSINESS_IMAGE": args.business_image.strip()}
        _immutable_business_image_reference(values)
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
        successor_floor: dict[str, Any] | None = None
        if args.release_version == release_226_tail.RELEASE_VERSION:
            if args.signed_build_manifest is None or args.post_promotion_canary is None:
                raise SystemExit(
                    "2.4.0 MIN_CLIENT_VERSION promotion requires "
                    "--signed-build-manifest and --post-promotion-canary"
                )
            successor_floor = _load_product_recovery_floor_chain(
                signed_build_manifest_path=args.signed_build_manifest,
                prepared_manifest_path=args.prepared_manifest,
                feed_promotion_readback_path=args.feed_promotion_readback,
                post_promotion_canary_path=args.post_promotion_canary,
            )
            prepared = successor_floor["prepared"]
            feed_receipt = successor_floor["feed_receipt"]
        else:
            prepared, feed_receipt = _load_feed_promotion_binding(
                prepared_manifest_path=args.prepared_manifest,
                feed_promotion_readback_path=args.feed_promotion_readback,
            )
        if not args.apply:
            requested_before = release_226_tail.PREVIOUS_VERSION if successor_floor is not None else "2.2.1"
            report = {
                "schema": (
                    "costflow.product_recovery_floor_plan.v1"
                    if successor_floor is not None
                    else "costflow.min_client_floor_plan.v1"
                ),
                "release_version": args.release_version,
                "mode": "dry-run",
                "target": "prod",
                "production_untouched": True,
                "ready_to_apply": True,
                "binding": dict(prepared["binding"]),
                "feed_readback": dict(feed_receipt["feed_readback"]),
                "requested": {
                    "before": requested_before,
                    "after": args.release_version,
                    "restart_service": "business_api",
                },
            }
            if successor_floor is not None:
                report.update(
                    {
                        "asset_set_sha256": successor_floor["asset_set_sha256"],
                        "post_promotion_canary": successor_floor[
                            "canary_descriptor"
                        ],
                    }
                )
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
            **({"expected_operation": "version_floor"}
               if args.release_version == release_226_tail.RELEASE_VERSION else {}),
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
            target_version=args.release_version,
            expected_current_version=(
                release_226_tail.PREVIOUS_VERSION if args.release_version == release_226_tail.RELEASE_VERSION else "2.2.1"
            ),
            signed_build_manifest_path=args.signed_build_manifest,
            post_promotion_canary_path=args.post_promotion_canary,
        )
        _write_immutable_json(output_path, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    rollback_binding: tuple[str, str, Path, Path, dict[str, Any]] | None = None
    release_source_binding: dict[str, Any] | None = None
    expected_current_image_ids: set[str] = set()
    expected_rollback_image_ids: set[str] = set()
    expected_business_image_id = ""
    expected_business_current_image_id = ""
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
            if args.release_version == "2.2.2" and values.get("PHASE9_PUBLIC_8443_REOPEN_EVIDENCE")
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
            release_version=args.release_version,
            provider_firewall_snapshot=args.provider_firewall_snapshot,
            expected_provider_firewall_snapshot_sha256=args.expected_provider_firewall_snapshot_sha256,
            expected_public_ip=str(values.get("PHASE9_SSH_HOST") or "").strip(),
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
        product_recovery: dict[str, Any] | None = None
        if args.release_version == release_226_tail.RELEASE_VERSION:
            expected_business_current_image_id = _clean_image_id(
                _required_apply_value(
                    args.expected_business_current_image_id,
                    option="--expected-business-current-image-id",
                ),
                field="expected current business image",
            )
            if args.signed_build_manifest is None:
                raise SystemExit("--signed-build-manifest is required for release 2.4.0")
            product_recovery = _load_product_recovery_signed_build(
                args.signed_build_manifest
            )
            release_source_binding = dict(product_recovery["binding"])
        else:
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
        product_recovery = None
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
            public_8443_reopen_evidence=(reopen_path if args.release_version == "2.2.2" else None),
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
            release_version=args.release_version,
            **({"candidate_migration_profile": args.candidate_migration_profile,
                "expected_previous_release_version": args.expected_previous_release_version,
                "signed_build_manifest_path": args.signed_build_manifest}
               if args.candidate_migration_profile else {}),
            **(
                {
                    "expected_business_current_image_id": expected_business_current_image_id,
                    "provider_firewall_snapshot": args.provider_firewall_snapshot,
                    "expected_provider_firewall_snapshot_sha256": args.expected_provider_firewall_snapshot_sha256,
                }
                if args.release_version == release_226_tail.RELEASE_VERSION
                else {}
            ),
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
        if args.release_version == release_226_tail.RELEASE_VERSION:
            assert product_recovery is not None
            report = _product_recovery_deploy_report(
                generated_at=generated_at,
                binding=release_source_binding,
                asset_set_sha256=product_recovery["asset_set_sha256"],
                signed_build=product_recovery["signed_build"],
                target=args.target,
                steps=steps,
                plan=public_plan,
                deployment_readback=deployment_readback,
                rollback_report=rollback_report,
            )
        else:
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
                "production_prewrite_backup": deployment_readback[
                    "production_prewrite_backup"
                ],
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

"""Prepare the local Phase 9 cutover secret environment file.

The generated file lives outside the repository and must not be committed. The
script preserves existing values, fills only locally generatable secrets, and
prints a missing-field checklist without echoing secret values.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import string
import ssl
import subprocess
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_ENV_PATH = Path.home() / ".costflow-secrets" / "phase9-cutover.env"

DISCOVER_OR_PROVIDE_KEYS = (
    "PHASE9_SSH_HOST",
    "PHASE9_SSH_PORT",
    "PHASE9_SSH_USER",
    "PHASE9_SSH_KEY_PATH",
    "PHASE9_SERVER_SUPABASE_DIR",
    "PHASE9_SERVER_COMPOSE_FILE",
    "PHASE9_KONG_YML_PATH",
    "PHASE9_STAGING_DB_DSN",
    "PHASE9_PROD_DB_DSN",
    "PHASE9_SHADOW_DB_DSN",
    "PHASE9_SUPABASE_URL",
    "PHASE9_SUPABASE_ANON_KEY",
    "PHASE9_SERVICE_ROLE_KEY",
    "PHASE9_COS_STAGING_BUCKET",
    "PHASE9_COS_PROD_BUCKET",
    "PHASE9_COS_REGION",
    "PHASE9_COS_SECRET_ID",
    "PHASE9_COS_SECRET_KEY",
    "PHASE9_SIGNING_PFX_PATH",
    "PHASE9_SIGNING_PFX_PASSWORD",
    "PHASE9_ADMIN_USERNAME",
    "PHASE9_ADMIN_RESET_PASSWORD",
    "PHASE9_TEST_EDITOR_USERNAME",
    "PHASE9_TEST_EDITOR_PASSWORD",
    "PHASE9_REMOTE_USER_CONTACT",
    "PHASE9_VM_NAME_OR_PATH",
)

GENERATED_KEYS = {
    "PHASE9_ENV_ID": lambda: secrets.token_hex(8),
    "PHASE9_GENERATED_AT": lambda: datetime.now(timezone.utc).isoformat(),
    "PHASE9_ADMIN_RESET_PASSWORD": lambda: _strong_password(),
    "PHASE9_TEST_EDITOR_PASSWORD": lambda: _strong_password(),
    "PHASE9_BUSINESS_DB_PASSWORD": lambda: _strong_password(24),
    "PHASE9_BACKUP_ARCHIVE_PASSWORD": lambda: _strong_password(32),
    "PHASE9_DIAGNOSTIC_ARCHIVE_PASSWORD": lambda: _strong_password(32),
    "PHASE9_TOTP_RECOVERY_CODE": lambda: _strong_password(24),
}

DEFAULTS = {
    "PHASE9_SSH_PORT": "22",
    "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
    "PHASE9_KONG_YML_PATH": "volumes/api/kong.yml",
}

COMMON_TEST_USERNAMES = ("test", "qa", "uat", "demo", "ceshi")
VM_FILE_PATTERNS = ("*.vbox", "*.vmcx", "*.vmx", "*.ova", "*.qcow2", "*.vdi", "*.vhdx")


def _strong_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(ch.islower() for ch in value)
            and any(ch.isupper() for ch in value)
            and any(ch.isdigit() for ch in value)
            and any(not ch.isalnum() for ch in value)
        ):
            return value


def _parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


def _parse_key_value_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


def _maybe_set(values: dict[str, str], key: str, value: str | None) -> None:
    if values.get(key):
        return
    normalized = str(value or "").strip()
    if normalized:
        values[key] = normalized


def _expand_home_path(raw: str) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    return str(Path(value).expanduser())


def _parse_ssh_config(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    sections: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        key, value = parts[0].lower(), parts[1].strip()
        if key == "host":
            if current:
                sections.append(current)
            current = {"host": value}
            continue
        if current is None:
            continue
        current[key] = value
    if current:
        sections.append(current)
    return sections


def _discover_from_ssh_config(values: dict[str, str]) -> None:
    config_path = Path.home() / ".ssh" / "config"
    sections = _parse_ssh_config(config_path)
    if not sections:
        return
    chosen: dict[str, str] | None = None
    for candidate in sections:
        host_alias = candidate.get("host", "").strip().lower()
        if host_alias == "costflow-prod":
            chosen = candidate
            break
    if chosen is None:
        for candidate in sections:
            host_alias = candidate.get("host", "").strip().lower()
            if "costflow" in host_alias and "prod" in host_alias:
                chosen = candidate
                break
    if chosen is None:
        return
    _maybe_set(values, "PHASE9_SSH_HOST", chosen.get("hostname"))
    _maybe_set(values, "PHASE9_SSH_USER", chosen.get("user"))
    _maybe_set(values, "PHASE9_SSH_PORT", chosen.get("port"))
    identity = _expand_home_path(chosen.get("identityfile", ""))
    if identity and Path(identity).is_file():
        _maybe_set(values, "PHASE9_SSH_KEY_PATH", identity)


def _discover_from_cos_conf(values: dict[str, str]) -> None:
    cos_path = Path.home() / ".cos.conf"
    if not cos_path.is_file():
        return
    conf = _parse_key_value_text(cos_path.read_text(encoding="utf-8", errors="replace"))
    bucket = conf.get("bucket", "")
    _maybe_set(values, "PHASE9_COS_STAGING_BUCKET", bucket)
    _maybe_set(values, "PHASE9_COS_PROD_BUCKET", bucket)
    _maybe_set(values, "PHASE9_COS_REGION", conf.get("region"))
    _maybe_set(values, "PHASE9_COS_SECRET_ID", conf.get("secret_id"))
    _maybe_set(values, "PHASE9_COS_SECRET_KEY", conf.get("secret_key"))


def _discover_signing_material(values: dict[str, str]) -> None:
    default_pfx = Path(r"C:\CostFlowSigningCerts\code-signing.pfx")
    if default_pfx.is_file():
        _maybe_set(values, "PHASE9_SIGNING_PFX_PATH", str(default_pfx))
    pfx_password = (
        os.environ.get("COSTFLOW_PFX_PASSWORD")
        or os.environ.get("costflow_pfx_password")
        or ""
    ).strip()
    if not pfx_password:
        try:
            user_value = os.popen(
                'powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable(\'COSTFLOW_PFX_PASSWORD\',\'User\')"'
            ).read()
            machine_value = os.popen(
                'powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable(\'COSTFLOW_PFX_PASSWORD\',\'Machine\')"'
            ).read()
            pfx_password = (user_value or machine_value or "").strip()
        except Exception:
            pfx_password = ""
    _maybe_set(values, "PHASE9_SIGNING_PFX_PASSWORD", pfx_password)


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


def _run_ssh(values: dict[str, str], remote_cmd: str, *, timeout: int = 20) -> str:
    base = _ssh_base(values)
    if base is None:
        return ""
    try:
        completed = subprocess.run(
            [*base, remote_cmd],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except Exception:
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _discover_remote_server_paths(values: dict[str, str]) -> None:
    if values.get("PHASE9_SERVER_SUPABASE_DIR"):
        return
    resolved = _run_ssh(values, "cd ~/supabase/docker 2>/dev/null && pwd")
    _maybe_set(values, "PHASE9_SERVER_SUPABASE_DIR", resolved)


def _discover_remote_supabase(values: dict[str, str]) -> None:
    _discover_remote_server_paths(values)
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        return
    env_text = _run_ssh(values, f"cat {server_dir}/.env")
    if env_text:
        remote_env = _parse_key_value_text(env_text)
        host = (values.get("PHASE9_SSH_HOST") or "").strip()
        https_port = (remote_env.get("KONG_HTTPS_PORT") or "8443").strip() or "8443"
        _maybe_set(values, "PHASE9_SUPABASE_URL", f"https://{host}:{https_port}")
        _maybe_set(values, "PHASE9_SUPABASE_ANON_KEY", remote_env.get("ANON_KEY"))
        _maybe_set(values, "PHASE9_SERVICE_ROLE_KEY", remote_env.get("SERVICE_ROLE_KEY"))
        if remote_env.get("BUSINESS_DB_DSN"):
            _maybe_set(values, "PHASE9_PROD_DB_DSN", remote_env.get("BUSINESS_DB_DSN"))
    info_text = _run_ssh(values, "cat ~/costflow-supabase-info.txt")
    if info_text and not values.get("PHASE9_SUPABASE_URL"):
        info = _parse_key_value_text(info_text)
        raw_url = (info.get("URL") or "").strip().rstrip("/")
        if raw_url.startswith("http://"):
            host = raw_url.split("://", 1)[1].split(":", 1)[0]
            _maybe_set(values, "PHASE9_SUPABASE_URL", f"https://{host}:8443")


def _fetch_remote_users(values: dict[str, str]) -> list[dict[str, Any]]:
    supabase_url = (values.get("PHASE9_SUPABASE_URL") or "").strip().rstrip("/")
    service_role = (values.get("PHASE9_SERVICE_ROLE_KEY") or "").strip()
    if not supabase_url or not service_role:
        return []
    request = urllib.request.Request(
        f"{supabase_url}/auth/v1/admin/users",
        headers={
            "apikey": service_role,
            "Authorization": f"Bearer {service_role}",
        },
    )
    try:
        with urllib.request.urlopen(
            request,
            context=ssl._create_unverified_context(),
            timeout=15,
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return []
    users = payload.get("users", payload)
    return users if isinstance(users, list) else []


def _username_from_user(user: dict[str, Any]) -> str:
    meta = user.get("user_metadata") or {}
    username = str(meta.get("username") or "").strip()
    if username:
        return username
    email = str(user.get("email") or "").strip()
    return email.split("@", 1)[0] if email else ""


def _pick_test_editor_username(usernames: list[str]) -> str:
    exact_matches = [
        username
        for username in usernames
        if any(token in username.lower() for token in COMMON_TEST_USERNAMES)
    ]
    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(usernames) == 1:
        return usernames[0]
    return ""


def _discover_remote_usernames(values: dict[str, str]) -> None:
    users = _fetch_remote_users(values)
    if not users:
        return
    admins: list[str] = []
    editors: list[str] = []
    for user in users:
        username = _username_from_user(user)
        role = str((user.get("app_metadata") or {}).get("role") or "").strip()
        if not username:
            continue
        if role in {"super_admin", "admin"}:
            admins.append(username)
        elif role == "editor":
            editors.append(username)
    if len(admins) == 1:
        _maybe_set(values, "PHASE9_ADMIN_USERNAME", admins[0])
    picked_editor = _pick_test_editor_username(editors)
    _maybe_set(values, "PHASE9_TEST_EDITOR_USERNAME", picked_editor)


def _discover_vm_candidates() -> list[str]:
    candidates: list[str] = []
    search_roots: list[Path] = []
    default_virtualbox_dir = Path.home() / "VirtualBox VMs"
    if default_virtualbox_dir.exists():
        search_roots.append(default_virtualbox_dir)
    mumu_xml = Path.home() / ".MUMUVMM" / "VirtualBox.xml"
    if mumu_xml.is_file():
        try:
            root = ET.fromstring(mumu_xml.read_text(encoding="utf-8", errors="replace"))
            for node in root.iter():
                folder = node.attrib.get("defaultMachineFolder")
                if folder:
                    candidate_dir = Path(folder)
                    if candidate_dir.exists():
                        search_roots.append(candidate_dir)
                    break
        except ET.ParseError:
            pass
    seen: set[str] = set()
    for root in search_roots:
        for pattern in VM_FILE_PATTERNS:
            for path in root.rglob(pattern):
                if not path.exists():
                    continue
                rendered = str(path)
                if rendered in seen:
                    continue
                seen.add(rendered)
                candidates.append(rendered)
    return candidates


def _discover_vm_reference(values: dict[str, str]) -> None:
    if values.get("PHASE9_VM_NAME_OR_PATH"):
        return
    candidates = _discover_vm_candidates()
    if len(candidates) == 1:
        values["PHASE9_VM_NAME_OR_PATH"] = candidates[0]


def _autodiscover(values: dict[str, str]) -> None:
    _discover_from_ssh_config(values)
    _discover_from_cos_conf(values)
    _discover_signing_material(values)
    _discover_remote_supabase(values)
    _discover_remote_usernames(values)
    _discover_vm_reference(values)


def _render(values: dict[str, str]) -> str:
    lines = [
        "# CostFlow Phase 9 cutover secrets",
        "# Generated outside the repo. Do not commit or paste this file into chat.",
        "",
    ]
    all_keys = tuple(dict.fromkeys((*GENERATED_KEYS.keys(), *DISCOVER_OR_PROVIDE_KEYS)))
    for key in all_keys:
        lines.append(f"{key}={values.get(key, '')}")
    lines.append("")
    return "\n".join(lines)


def prepare_env(path: Path) -> tuple[Path, list[str]]:
    values = _parse_env(path)
    for key, value in DEFAULTS.items():
        values.setdefault(key, value)
    for key, factory in GENERATED_KEYS.items():
        if not values.get(key):
            values[key] = factory()
    _autodiscover(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render(values), encoding="utf-8")
    missing = [key for key in DISCOVER_OR_PROVIDE_KEYS if not values.get(key)]
    return path, missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    args = parser.parse_args()

    path, missing = prepare_env(args.path)
    print(f"phase9 env prepared: {path}")
    print("secret values were not printed")
    if missing:
        print("missing required/discoverable fields:")
        for key in missing:
            print(f"- {key}")
        return 2
    print("all required fields are present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
